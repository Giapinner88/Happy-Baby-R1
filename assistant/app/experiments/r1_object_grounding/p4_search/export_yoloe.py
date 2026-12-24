"""Build the open-vocabulary detector of front_gate on a workstation with ultralytics, torch and onnx (AGPL-3.0).

  python3 export_yoloe.py OUT_DIR     writes OUT_DIR/yoloe.onnx and OUT_DIR/yoloe.classes.json

The words are front_gate.VOCABULARY, fixed into the weights, so the robot needs no text encoder. The model answers
like the YOLO26n one (class logits, then boxes as centre and size in 0..1) with one column for every word, so
front_gate and yolo_engine.py read both. ultralytics downloads the weights and the text encoder into OUT_DIR/work.
"""
import json
import os
from pathlib import Path
import sys

from front_gate import SIZE, VOCABULARY

WEIGHTS = "yoloe-26m-seg.pt"


def main(target):
    import numpy as np
    import onnx
    from onnx import TensorProto, helper
    from ultralytics import YOLOE
    target = Path(target).resolve()
    (target / "work").mkdir(parents=True, exist_ok=True)
    os.chdir(target / "work")
    model = YOLOE(WEIGHTS)
    names = list(VOCABULARY)
    model.set_classes(names, model.get_text_pe(names))
    full = onnx.load(model.export(format="onnx", opset=17, imgsz=SIZE, device="cpu", batch=1))
    graph = full.graph
    made = {out: node for node in graph.node for out in node.output}
    # output0 = [box (cx, cy, w, h in pixels), sigmoid(class logits), mask values] per anchor. The masks are dropped.
    joined = made[graph.output[0].name]
    assert joined.op_type == "Concat", joined.op_type
    head = made[joined.input[0]]
    if head.op_type == "Concat":        # boxes and scores are joined first, the mask values after them
        joined = head
    boxes, sigmoid = joined.input[0], made[joined.input[1]]
    assert sigmoid.op_type == "Sigmoid", sigmoid.op_type
    graph.initializer.append(helper.make_tensor("input_size", TensorProto.FLOAT, [], [float(SIZE)]))
    graph.node.extend([
        helper.make_node("Div", [boxes, "input_size"], ["boxes_unit"]),
        helper.make_node("Transpose", ["boxes_unit"], ["pred_boxes"], perm=[0, 2, 1]),
        helper.make_node("Transpose", [sigmoid.input[0]], ["logits"], perm=[0, 2, 1]),
    ])
    anchors = sum((SIZE // stride) ** 2 for stride in (8, 16, 32))
    del graph.output[:]
    graph.output.extend([helper.make_tensor_value_info("logits", TensorProto.FLOAT, [1, anchors, len(names)]),
                         helper.make_tensor_value_info("pred_boxes", TensorProto.FLOAT, [1, anchors, 4])])
    source = graph.input[0].name
    graph.input[0].name = "pixel_values"
    for node in graph.node:
        for index, value in enumerate(node.input):
            if value == source:
                node.input[index] = "pixel_values"
    del graph.value_info[:]
    onnx.save(full, "full.onnx")
    path = target / "yoloe.onnx"
    onnx.utils.extract_model("full.onnx", str(path), ["pixel_values"], ["logits", "pred_boxes"])   # drops the mask branch
    onnx.checker.check_model(str(path))
    path.with_suffix(".classes.json").write_text(json.dumps(names, ensure_ascii=False) + "\n", encoding="utf-8")
    import onnxruntime as ort
    logits, out = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"]).run(
        None, {"pixel_values": np.zeros((1, 3, SIZE, SIZE), np.float32)})
    assert logits.shape == (1, anchors, len(names)) and out.shape == (1, anchors, 4)
    print(path, len(names), "words", sorted({node.op_type for node in onnx.load(str(path)).graph.node}))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
