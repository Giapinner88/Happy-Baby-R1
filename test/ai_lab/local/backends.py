"""Real backends for LocalAdapter: sherpa-onnx for speech, llama-server for text and images.

Importing this file loads no model library. The server is bound to 127.0.0.1 and dies with us.
"""
import base64
import ctypes
import http.client
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import tempfile
import time
import wave

from adapter import GESTURES, LocalAIError, Reply, Timing

# Tools of the assistant mode. cancel_approach and approach_status belong to another mode.
NO_ARGS = ("inspect_camera", "cancel_task", "task_status", "cancel_gesture", "get_gesture_status")
QUERY = ("find_and_point", "approach_object")
SPEECH = ("chat", "clarify", "unsupported")

SYSTEM_PROMPT = """Bạn là Happy Baby, robot hình người nói tiếng Việt, thân thiện với trẻ em.
Mỗi lượt, chọn đúng một intent rồi viết "say" là câu nói với người dùng, tối đa hai câu ngắn.

Intent:
- chat: trò chuyện, chào hỏi, kiến thức chung, tính toán, đếm số. Cũng dùng khi người dùng dặn KHÔNG làm một việc mà lúc đó robot đang rảnh: chỉ cần đồng ý bằng lời.
- inspect_camera: câu hỏi về vật đang có quanh robot (có gì, mấy cái, màu gì, ở đâu), phải nhìn mới trả lời được. "say" chỉ nói là sẽ nhìn, không đoán trước kết quả. Kiến thức chung về đồ vật là chat.
- find_and_point: yêu cầu tìm hoặc chỉ một vật có tên. "query" là tên vật kèm màu.
- approach_object: ra lệnh cho robot đi tới một vật có tên. "query" là tên vật kèm màu. Từ chỉ trỏ như "đó", "kia", "ấy" không phải là tên vật: khi đó dùng clarify.
- cancel_task: yêu cầu dừng hoặc hủy việc robot đang làm. Chỉ dùng khi dòng trạng thái ghi robot đang làm một việc.
- task_status: hỏi việc đang làm tới đâu.
- perform_gesture: yêu cầu làm một cử chỉ: wave (vẫy tay), heart (thả tim), handshake (bắt tay), cool_pose (tạo dáng ngầu), determined (quyết tâm), give_gift (tặng quà).
- cancel_gesture: yêu cầu dừng cử chỉ đang làm.
- get_gesture_status: hỏi cử chỉ đã xong chưa.
- clarify: muốn robot làm nhưng thiếu tên vật (chỉ nói "cái kia", "chỗ ấy") hoặc không rõ ý. "say" là câu hỏi lại.
- unsupported: việc robot không làm được, như cầm, gắp, mang, đưa đồ vật, bế người, nấu ăn, gọi điện. "say" nói rõ là không làm được.

Quy tắc:
- Dòng trạng thái ghi "đang rảnh" nghĩa là không có gì để hủy.
- Lời phủ định ("đừng", "không cần", "thôi") không bao giờ là yêu cầu hành động.
- Khi người dùng tự sửa lời, chỉ theo ý cuối cùng.
- Với intent là hành động, "say" không được nói là đã làm xong."""

IMAGE_PROMPT = "Bạn nhìn ảnh và trả lời bằng tiếng Việt, thật ngắn, chỉ dựa vào những gì có trong ảnh."


def _branch(names, **extra):
    fields = {"intent": {"enum": list(names)}, **extra, "say": {"type": "string"}}
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


SCHEMA = {"anyOf": [
    _branch(SPEECH + NO_ARGS),
    _branch(QUERY, query={"type": "string", "minLength": 1}),
    _branch(("perform_gesture",), gesture_id={"enum": sorted(GESTURES)}),
]}


def parse_decision(text):
    """Turn the constrained JSON into (intent, say, raw proposals). LocalAdapter still validates them."""
    try:
        data = json.loads(text)
        intent, say = data.pop("intent"), data.pop("say")
    except (ValueError, KeyError, AttributeError, TypeError):
        raise LocalAIError("backend_error", "reply is not the agreed JSON") from None
    return intent, say, () if intent in SPEECH else ({"name": intent, "args": data},)


class SherpaBackend:
    name, is_stub = "sherpa-onnx", False

    def __init__(self, model_id, paths, threads=4, recognizer=None):
        self.model_id, self.threads = model_id, threads
        started = time.perf_counter()
        if recognizer is None:
            import sherpa_onnx
            recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
                encoder=str(paths["encoder"]), decoder=str(paths["decoder"]), joiner=str(paths["joiner"]),
                tokens=str(paths["tokens"]), num_threads=threads, provider="cpu",
                decoding_method="greedy_search")
        self.recognizer = recognizer
        self.load_ms = 1000 * (time.perf_counter() - started)

    def transcribe(self, wav):
        import numpy as np
        with wave.open(str(wav), "rb") as handle:
            rate = handle.getframerate()
            pcm = np.frombuffer(handle.readframes(handle.getnframes()), dtype="<i2")
        started = time.perf_counter()
        stream = self.recognizer.create_stream()
        stream.accept_waveform(rate, pcm.astype(np.float32) / 32768)
        self.recognizer.decode_stream(stream)
        total = 1000 * (time.perf_counter() - started)
        return Reply(stream.result.text, timing=Timing(load_ms=self.load_ms, total_ms=total,
                                                       audio_ms=1000 * len(pcm) / rate))

    def chat(self, text, image):
        raise LocalAIError("backend_error", "ASR backend has no chat")


def post_stream(port, payload, timeout):
    """Yield the JSON events of one streamed completion from loopback."""
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        link.request("POST", "/v1/chat/completions", json.dumps(payload), {"Content-Type": "application/json"})
        answer = link.getresponse()
        if answer.status != 200:
            raise LocalAIError("backend_error", "HTTP %d" % answer.status)
        for line in answer:
            if line.startswith(b"data: ") and line.strip() != b"data: [DONE]":
                yield json.loads(line[6:])
    finally:
        link.close()


def with_image(text, image):
    raw = Path(image).read_bytes()
    url = "data:image/%s;base64,%s" % ("png" if raw[:1] == b"\x89" else "jpeg", base64.b64encode(raw).decode())
    return [{"type": "image_url", "image_url": {"url": url}}, {"type": "text", "text": text}]


class LlamaBackend:
    """Text goes through the intent schema. A question with an image gets a plain answer, no tools."""
    name, is_stub = "llama-server", False

    def __init__(self, model_id, port, timeout=60, load_ms=None, send=post_stream):
        self.model_id, self.port, self.timeout, self.load_ms, self.send = model_id, port, timeout, load_ms, send

    def transcribe(self, wav):
        raise LocalAIError("backend_error", "VLM backend has no ASR")

    def chat(self, text, image, max_tokens=160):
        payload = {"temperature": 0, "seed": 0, "cache_prompt": False, "max_tokens": max_tokens, "stream": True}
        content = text
        if image is None:
            payload["response_format"] = {"type": "json_schema", "json_schema": {"name": "decision", "schema": SCHEMA}}
        else:
            content = with_image(text, image)
        payload["messages"] = [{"role": "system", "content": SYSTEM_PROMPT if image is None else IMAGE_PROMPT},
                               {"role": "user", "content": content}]
        started, first, parts, finish, timings = time.perf_counter(), None, [], None, {}
        for event in self.send(self.port, payload, self.timeout):
            if "error" in event:
                raise LocalAIError("backend_error", "server reported an error in the stream")
            timings = event.get("timings") or timings
            for choice in event.get("choices", ()):
                piece = choice.get("delta", {}).get("content")
                if piece:
                    first = first or time.perf_counter()
                    parts.append(piece)
                finish = choice.get("finish_reason") or finish
        ended, answer = time.perf_counter(), "".join(parts)
        if finish != "stop":  # cut by the token limit or by a dropped connection
            raise LocalAIError("backend_error", "reply not finished: %s" % finish)
        detail = {"prompt_tokens": timings.get("prompt_n"), "cached_tokens": timings.get("cache_n"),
                  "output_tokens": timings.get("predicted_n")}
        proposals = ()
        if image is None:
            detail["intent"], answer, proposals = parse_decision(answer)
        return Reply(answer, proposals, Timing(
            load_ms=self.load_ms, ttft_ms=first and 1000 * (first - started), prefill_ms=timings.get("prompt_ms"),
            decode_ms=timings.get("predicted_ms"), total_ms=1000 * (ended - started)), detail)


    def count_image_tokens(self, image):
        """Prompt size with the image less the same prompt without it (start and end markers included)."""
        sizes = []
        for content in (with_image("Tả ảnh.", image), "Tả ảnh."):
            payload = {"messages": [{"role": "user", "content": content}], "max_tokens": 1, "stream": True,
                       "cache_prompt": False}
            sizes += [e["timings"]["prompt_n"] for e in self.send(self.port, payload, self.timeout) if "timings" in e]
        return sizes[0] - sizes[1]


def healthy(port):
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        link.request("GET", "/health")
        return link.getresponse().status == 200
    except OSError:
        return False
    finally:
        link.close()


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _die_with_parent():
    ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0)


FACTS = {"file_type": r"print_info: file type\s+= (.+)", "gpu_layers": r"offloaded (\d+/\d+) layers",
         "kv": r"llama_kv_cache: size = (.+)", "flash_attention": r"Flash Attention (?:enabled|disabled)|flash attention is \w+",
         "gpu_buffers": r"CUDA0 +(\w+ buffer size = +[\d.]+ MiB)"}


class LlamaServer:
    """`with LlamaServer(...) as server`: started, ready, and always stopped."""
    FLAGS = ("-ngl", "99", "-c", "4096", "-np", "1", "--host", "127.0.0.1", "--offline", "--cache-ram", "0")

    def __init__(self, binary, weights, projector, port, timeout=180, probe=healthy, flags=FLAGS):
        for role, path in (("weights", weights), ("projector", projector)):
            if not Path(path).is_file():
                raise LocalAIError("asset_missing", role)
        self.command = [str(binary), "-m", str(weights), "--mmproj", str(projector), "--port", str(port), *flags]
        self.port, self.timeout, self.probe = port, timeout, probe
        self.load_ms = None

    def __enter__(self):
        self.log = tempfile.TemporaryFile()  # may hold paths, so it is read here and never kept
        started = time.perf_counter()
        self.process = subprocess.Popen(self.command, stdin=subprocess.DEVNULL, stdout=self.log,
                                        stderr=subprocess.STDOUT, preexec_fn=_die_with_parent)
        try:
            while not self.probe(self.port):
                if self.process.poll() is not None:
                    raise self._startup_error()
                if time.perf_counter() - started > self.timeout:
                    raise LocalAIError("timeout", "server not ready")
                time.sleep(0.05)
        except BaseException:
            self.stop()
            raise
        self.load_ms = 1000 * (time.perf_counter() - started)
        return self

    def __exit__(self, *_):
        self.stop()

    def output(self):
        # pread: the child shares this file offset, so seeking here would make it overwrite the log
        return os.pread(self.log.fileno(), 1 << 24, 0).decode(errors="replace")

    def facts(self):
        """What the server says it really did: file type, layers on GPU, KV types, attention, GPU buffers."""
        log = self.output()
        found = {k: re.findall(p, log) for k, p in FACTS.items()}
        return {k: [" ".join(v.split()) for v in seen] for k, seen in found.items()}

    def _startup_error(self):
        if re.search(r"failed to load (multimodal|clip) model|mismatch between text model and mmproj", self.output()):
            return LocalAIError("wrong_projector", "server refused the projector")
        return LocalAIError("backend_down", "server exited with code %s" % self.process.returncode)

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
