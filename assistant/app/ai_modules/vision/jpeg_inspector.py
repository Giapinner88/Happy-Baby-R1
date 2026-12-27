"""Persistent isolated native JPEG validation, without per-frame Python startup."""
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time
import threading


def _line(fd, timeout):
    result = bytearray()
    deadline = time.monotonic()+timeout
    while len(result) < 65536:
        remaining = deadline-time.monotonic()
        if remaining <= 0 or not select.select([fd], [], [], max(remaining, 0))[0]:
            raise TimeoutError('JPEG inspector timeout')
        char = os.read(fd, 1)
        if not char:
            raise EOFError('JPEG inspector closed')
        if char == b'\n':
            return json.loads(result)
        result.extend(char)
    raise ValueError('oversized JPEG inspector response')


class JpegInspector:
    def __init__(self, timeout_s=5.):
        self.timeout = timeout_s
        self.process = subprocess.Popen([sys.executable, '-u', str(Path(__file__).resolve()), '--worker'],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            if _line(self.process.stdout.fileno(), timeout_s) != {'ready': True}:
                raise ValueError('invalid JPEG inspector handshake')
        except BaseException:
            self.close()
            raise

    def inspect(self, path):
        self.process.stdin.write((json.dumps({'path': str(path)})+'\n').encode())
        self.process.stdin.flush()
        return _line(self.process.stdout.fileno(), self.timeout)

    def close(self):
        try:
            self.process.stdin.close()
            self.process.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        finally:
            self.process.stdout.close()


def worker():
    import cv2
    print(json.dumps({'ready': True}), flush=True)
    for line in sys.stdin:
        request = json.loads(line)
        with tempfile.TemporaryFile() as errors:
            saved = os.dup(2)
            message = None
            try:
                os.dup2(errors.fileno(), 2)
                image = cv2.imread(request['path'])
            except cv2.error as exc:
                image, message = None, str(exc)
            finally:
                os.dup2(saved, 2)
                os.close(saved)
            errors.seek(0)
            warning = errors.read().decode('utf-8', errors='replace').strip()
        print(json.dumps({'decoded': image is not None,
                          'shape': list(image.shape) if image is not None else None,
                          'decoder_stderr': warning, 'error': message,
                          'accepted': image is not None and not warning and not message}), flush=True)



_JPEG_WARN_TOKENS = (
    b'Corrupt JPEG data',
    b'Premature end of JPEG',
    b'Invalid JPEG file structure',
    b'Bogus Huffman',
    b'Invalid SOS',
)


def is_intact_jpeg_bytes(payload):
    """Fast O(N) byte-level JPEG framing & scan check (no decode).
    Rejects UDP-spliced packets with embedded SOI/EOI or unstuffed markers in baseline scan data."""
    if not payload:
        return False
    buf = payload.rstrip(b'\x00')
    n = len(buf)
    if n < 4 or buf[:2] != b'\xff\xd8' or buf[-2:] != b'\xff\xd9':
        return False
    pos = 2
    end = n - 2
    sof_marker = None
    saw_sos = False
    while pos < end:
        if buf[pos] != 0xff:
            return False
        while pos < end and buf[pos] == 0xff:
            pos += 1
        if pos >= end:
            return False
        marker = buf[pos]
        pos += 1
        if marker in (0x00, 0xd8, 0xd9):
            return False
        if 0xd0 <= marker <= 0xd7 or marker == 0x01:
            continue
        if pos + 2 > end:
            return False
        seg_len = (buf[pos] << 8) | buf[pos + 1]
        if seg_len < 2 or pos + seg_len > end:
            return False
        if 0xc0 <= marker <= 0xcf and marker not in (0xc4, 0xc8, 0xcc):
            sof_marker = marker
        pos += seg_len
        if marker == 0xda:
            saw_sos = True
            break
    if not saw_sos:
        return False
    baseline = (sof_marker == 0xc0)
    idx = buf.find(b'\xff', pos, end)
    while idx != -1:
        if idx + 1 >= end:
            break
        nxt = buf[idx + 1]
        if nxt == 0x00 or (0xd0 <= nxt <= 0xd7):
            pos = idx + 2
        elif nxt == 0xff:
            pos = idx + 1
        elif nxt in (0xd8, 0xd9):
            # Embedded SOI or premature EOI before the trailing EOI => spliced/extraneous UDP data.
            return False
        elif baseline:
            # Baseline single-scan JPEG cannot contain unstuffed non-RST markers inside entropy data.
            return False
        else:
            pos = idx + 2
        idx = buf.find(b'\xff', pos, end)
    return True


# Native libjpeg writes warnings to fd 2. Keep redirection scoped to a
# single decode and restore the caller's descriptor even on failure.
_decode_lock = threading.Lock()


def clean_imdecode(jpeg_bytes):
    """Decode once in the camera worker, dropping partial libjpeg results."""
    import cv2
    import numpy as np

    if not is_intact_jpeg_bytes(jpeg_bytes):
        return None
    with _decode_lock, tempfile.TemporaryFile() as errors:
        saved = os.dup(2)
        try:
            os.dup2(errors.fileno(), 2)
            image = cv2.imdecode(np.frombuffer(jpeg_bytes, np.uint8), cv2.IMREAD_COLOR)
        except cv2.error:
            return None
        finally:
            os.dup2(saved, 2)
            os.close(saved)
        errors.seek(0)
        warning = errors.read()
        if any(token in warning for token in _JPEG_WARN_TOKENS):
            return None
        if warning:
            os.write(2, warning)
        return image


if __name__ == '__main__':
    if sys.argv[1:] != ['--worker']:
        raise SystemExit('internal worker only')
    worker()
