"""Hold a known amount of GPU memory through libcuda, to check runner.py."""
import ctypes
import os
import sys
import time

mib, seconds = int(sys.argv[1]), float(sys.argv[2])
cuda = ctypes.CDLL("libcuda.so.1")


def call(name, *args):
    code = getattr(cuda, name)(*args)
    if code:
        sys.exit("%s failed: %d" % (name, code))


call("cuInit", 0)
count, device, context = ctypes.c_int(), ctypes.c_int(), ctypes.c_void_p()
call("cuDeviceGetCount", ctypes.byref(count))
call("cuDeviceGet", ctypes.byref(device), 0)
raw = (ctypes.c_ubyte * 16)()
call("cuDeviceGetUuid", raw, device)
wanted = os.environ["CUDA_VISIBLE_DEVICES"].removeprefix("GPU-").replace("-", "")
print("visible devices %d, uuid as requested: %s" % (count.value, bytes(raw).hex() == wanted))
call("cuCtxCreate_v2", ctypes.byref(context), 0, device)
pointer = ctypes.c_uint64()
call("cuMemAlloc_v2", ctypes.byref(pointer), ctypes.c_size_t(mib << 20))
time.sleep(seconds)
