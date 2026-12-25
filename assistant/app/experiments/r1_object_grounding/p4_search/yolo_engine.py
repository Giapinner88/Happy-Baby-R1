"""YOLO26n or the open-vocabulary YOLOE on the robot's GPU (TensorRT), with the same outputs as the ONNX Runtime session of front_gate.

  python3 yolo_engine.py convert yolo.onnx yolo_trt.onnx     workstation with the onnx package
  /usr/bin/python3 yolo_engine.py build yolo_trt.onnx yolo.onnx     on the robot: writes yolo.engine and yolo.engine.json

A YOLOE model from export_yoloe.py is ready for TensorRT, so build takes it twice: build yoloe.onnx yoloe.onnx.
For YOLO26n: TensorRT 8.5 on the Jetson cannot read opset 18 (ReduceMax with axes as an input), so convert rewrites it to
opset 17 with a fixed batch of one. An engine only runs on the kind of device that built it.

Loading takes about 3 s and every search is a new process, so hb_assistant keeps one process with the engine:
  python3 yolo_engine.py serve yolo.onnx [front_gate.json]     answers on SOCKET until its standard input closes
Next to the socket, yolo.beat holds the monotonic time at which the engine last worked; hb_assistant ends a process that lives without it.
With front_gate.json the same process also watches the open camera between the searches (watcher.py)."""
import ctypes
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import socket
import sys
import threading
import time

SYSTEM_TENSORRT = Path("/usr/lib/python3.8/dist-packages/tensorrt/__init__.py")  # JetPack package, not on PyPI
SOCKET = Path("/run/hb-approach/yolo.sock")      # RuntimeDirectory of hb_assistant
INPUT = (1, 3, 640, 640)
BEAT_S = 5.


def tensorrt():
    if "tensorrt" not in sys.modules and importlib.util.find_spec("tensorrt") is None:
        spec = importlib.util.spec_from_file_location("tensorrt", str(SYSTEM_TENSORRT))
        module = importlib.util.module_from_spec(spec)
        sys.modules["tensorrt"] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            del sys.modules["tensorrt"]
            raise
    import tensorrt as trt
    return trt


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def engine_for(model_path):
    """The engine next to yolo.onnx, only if it was built from exactly this model."""
    engine = Path(model_path).with_suffix(".engine")
    record = Path(str(engine) + ".json")
    if not engine.is_file() or not record.is_file():
        return None
    pinned = json.loads(record.read_text())
    if pinned["onnx_sha256"] != digest(model_path) or pinned["sha256"] != digest(engine):
        raise ValueError(f"{engine} does not belong to {model_path}; build it again")
    return engine


class EngineSession:
    """run(None, {"pixel_values": x}) -> [class scores, boxes], like onnxruntime.InferenceSession."""

    def __init__(self, path):
        import numpy as np
        trt = tensorrt()
        self.cuda = ctypes.CDLL("/usr/local/cuda/lib64/libcudart.so")
        self.cuda.cudaMalloc.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_size_t]
        self.cuda.cudaMemcpy.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
        self.cuda.cudaFree.argtypes = [ctypes.c_void_p]
        self._check(self.cuda.cudaFree(None))       # makes the CUDA context
        self.runtime = trt.Runtime(trt.Logger(trt.Logger.ERROR))
        self.engine = self.runtime.deserialize_cuda_engine(Path(path).read_bytes())
        if self.engine is None:
            raise RuntimeError("TensorRT cannot load " + str(path))
        self.context = self.engine.create_execution_context()
        self.lock = threading.Lock()
        self.inputs, self.outputs, self.pointers = [], [], []
        for index in range(self.engine.num_bindings):
            # trt.nptype fails with NumPy 1.24 (np.bool); this model has float32 only.
            if self.engine.get_binding_dtype(index) != trt.float32:
                raise ValueError("float32 bindings required")
            host = np.empty(tuple(self.engine.get_binding_shape(index)), np.float32)
            pointer = ctypes.c_void_p()
            self._check(self.cuda.cudaMalloc(ctypes.byref(pointer), host.nbytes))
            self.pointers.append(pointer)
            (self.inputs if self.engine.binding_is_input(index) else self.outputs).append((host, pointer))
        self.outputs.sort(key=lambda item: -item[0].shape[-1])      # the class scores, then 4 box values
        if len(self.inputs) != 1 or len(self.outputs) != 2 or not self.outputs[0][0].shape[-1] > self.outputs[1][0].shape[-1] == 4:
            raise ValueError("not a YOLO detector engine")

    @staticmethod
    def _check(status):
        if status:
            raise RuntimeError(f"CUDA error {status}")

    def run(self, _names, feed):
        (x,), (host, pointer) = feed.values(), self.inputs[0]
        if x.shape != host.shape:
            raise ValueError(f"input {x.shape}, expected {host.shape}")
        with self.lock:
            host[...] = x
            self._check(self.cuda.cudaMemcpy(pointer, host.ctypes.data, host.nbytes, 1))
            if not self.context.execute_v2([item.value for item in self.pointers]):
                raise RuntimeError("TensorRT execution failed")
            for out, source in self.outputs:
                self._check(self.cuda.cudaMemcpy(out.ctypes.data, source, out.nbytes, 2))
            return [out.copy() for out, _ in self.outputs]


def _read(stream, array):
    if stream.readinto(memoryview(array).cast("B")) != array.nbytes:
        raise ConnectionError("the YOLO process closed the connection")
    return array


def serve(model_path, path=None, config=None):
    """Greeting: one JSON line with the model hash and output shapes. Then raw float32: a picture in, the outputs back."""
    import numpy as np
    path = Path(path or SOCKET)
    engine = engine_for(model_path)
    if engine is None:
        raise FileNotFoundError(f"no engine next to {model_path}")
    session = EngineSession(engine)
    shapes = [out.shape for out in session.run(None, {"pixel_values": np.zeros(INPUT, np.float32)})]     # the first run is slow
    greeting = json.dumps({"onnx_sha256": digest(model_path), "shapes": shapes}).encode() + b"\n"

    connected = []

    def client(connection):
        connected.append(connection)        # a search: the watcher waits until it is over
        with connection, connection.makefile("rb") as stream:
            try:
                connection.sendall(greeting)
                while True:
                    outputs = session.run(None, {"pixel_values": _read(stream, np.empty(INPUT, np.float32))})
                    connection.sendall(b"".join(out.tobytes() for out in outputs))
            except OSError:
                pass        # the search is over
            finally:
                connected.remove(connection)

    path.unlink(missing_ok=True)
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(str(path))
    path.chmod(0o600)
    listener.listen(4)

    def accept():
        while True:
            threading.Thread(target=client, args=(listener.accept()[0],), daemon=True).start()

    def beat():
        """Only a picture that went through the engine counts: a process can live, and take connections, while the GPU never answers again."""
        path_of_beat, part = path.with_suffix(".beat"), path.with_suffix(".beat.part")
        while True:
            try:
                session.run(None, {"pixel_values": np.zeros(INPUT, np.float32)})
                part.write_text(repr(time.monotonic()))
                os.replace(part, path_of_beat)      # nobody reads half a number
            except Exception as error:              # said by its silence too: the parent starts the process again
                print("the YOLO engine fails: %r" % error, file=sys.stderr, flush=True)
            time.sleep(BEAT_S)

    for target in (accept, beat):
        threading.Thread(target=target, daemon=True).start()
    print("YOLO is ready on the GPU", flush=True)
    watcher = None
    if config is not None:
        import watcher as module
        watcher = module.start(session, model_path, config, lambda: len(connected))
    for line in sys.stdin.buffer:       # the parent holds the other end, so this process never outlives it
        if watcher:
            watcher.note(line.decode(errors="replace"))
    path.unlink(missing_ok=True)
    os._exit(0)             # leaving Python while CUDA works can crash


class RemoteSession:
    """run() like EngineSession, by the process that `serve` started. Any trouble is an OSError or ValueError."""

    def __init__(self, model_path, path=None):
        self.socket = socket.socket(socket.AF_UNIX)
        self.socket.settimeout(3)
        self.socket.connect(str(path or SOCKET))
        self.stream = self.socket.makefile("rb")
        greeting = json.loads(self.stream.readline())
        if greeting["onnx_sha256"] != digest(model_path):
            raise ValueError("the YOLO process has another model")
        self.shapes = [tuple(shape) for shape in greeting["shapes"]]
        self.lock = threading.Lock()

    def run(self, _names, feed):
        import numpy as np
        (x,) = feed.values()
        if x.shape != INPUT:
            raise ValueError(f"input {x.shape}, expected {INPUT}")
        with self.lock:
            self.socket.sendall(np.ascontiguousarray(x, np.float32).tobytes())
            return [_read(self.stream, np.empty(shape, np.float32)) for shape in self.shapes]


def convert(source, target):
    import numpy as np
    import onnx
    from onnx import helper, numpy_helper
    model = onnx.load(source)
    graph = model.graph
    values = {item.name: numpy_helper.to_array(item) for item in graph.initializer}
    values.update({node.output[0]: numpy_helper.to_array(node.attribute[0].t)
                   for node in graph.node if node.op_type == "Constant"})
    for node in graph.node:
        if node.op_type == "ReduceMax" and len(node.input) > 1:
            axes = [int(axis) % 3 for axis in np.atleast_1d(values[node.input[1]])]     # (batch, anchors, classes)
            del node.input[1]
            node.attribute.append(helper.make_attribute("axes", axes))
        if node.op_type == "Split":
            for item in [item for item in node.attribute if item.name == "num_outputs"]:
                node.attribute.remove(item)
    for value in list(graph.input) + list(graph.output):
        value.type.tensor_type.shape.dim[0].Clear()
        value.type.tensor_type.shape.dim[0].dim_value = 1
    for item in model.opset_import:
        if item.domain == "":
            item.version = 17
    del graph.value_info[:]
    onnx.checker.check_model(model)
    onnx.save(model, target)
    import onnxruntime as ort
    x = np.random.default_rng(0).random((1, 3, 640, 640), np.float32)
    old, new = (ort.InferenceSession(str(path), providers=["CPUExecutionProvider"]).run(None, {"pixel_values": x})
                for path in (source, target))
    assert all(np.array_equal(a, b) for a, b in zip(old, new)), "the converted model answers differently"


def build(converted, model_path):
    trt = tensorrt()
    logger = trt.Logger(trt.Logger.ERROR)
    builder = trt.Builder(logger)
    network = builder.create_network(1 << int(trt.NetworkDefinitionCreationFlag.EXPLICIT_BATCH))
    parser = trt.OnnxParser(network, logger)
    if not parser.parse(Path(converted).read_bytes()):
        sys.exit("TensorRT cannot read %s: %s" % (converted, [str(parser.get_error(i)) for i in range(parser.num_errors)]))
    config = builder.create_builder_config()
    config.set_flag(trt.BuilderFlag.FP16)
    data = builder.build_serialized_network(network, config)
    if data is None:
        sys.exit("TensorRT engine build failed")
    engine = Path(model_path).with_suffix(".engine")
    engine.write_bytes(bytes(data))
    Path(str(engine) + ".json").write_text(json.dumps(
        {"onnx_sha256": digest(model_path), "sha256": digest(engine), "precision": "fp16", "tensorrt": trt.__version__}) + "\n")


if __name__ == "__main__":
    commands = {"convert": (convert, 2), "build": (build, 2), "serve": (serve, 1)}
    command, count = commands.get(sys.argv[1] if len(sys.argv) > 1 else "", (None, 0))
    arguments = sys.argv[2:]
    if command is serve and len(arguments) == 2:
        serve(arguments[0], config=arguments[1])
    if command is None or len(arguments) != count:
        sys.exit(__doc__)
    command(*arguments)
