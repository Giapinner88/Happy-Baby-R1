"""Stand-in for r1_video_rpc_probe.py: same CLI the product calls, no DDS.

Copies the JPEG named by HB_STUB_JPEG into --save-dir after an optional
HB_STUB_DELAY_MS. Imports only os/sys/time so its start-up cost stays close to
a bare interpreter; the real probe imports far more and is NOT measured here.
"""
import os
import sys
import time

args = sys.argv[1:]
save_dir = args[args.index("--save-dir") + 1]
delay = float(os.environ.get("HB_STUB_DELAY_MS", "0"))
if delay > 0:
    time.sleep(delay / 1000.0)
with open(os.environ["HB_STUB_JPEG"], "rb") as source:
    data = source.read()
with open(os.path.join(save_dir, "frame_0000.jpg"), "wb") as target:
    target.write(data)
