"""Offline costs on the path from releasing the button to the first spoken words.

Real pipeline code, no provider and no audio device: this measures local overhead
and how much text the TTS stage waits for, not the latency a person hears.
"""
import asyncio
import json
from pathlib import Path
import statistics
import sys
import time
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "voice"))

from loguru import logger
from pipecat.frames.frames import InputAudioRawFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMUserAggregator
from pipecat.services.openai.realtime import events as rt
from pipecat.services.openai.realtime.llm import OpenAIRealtimeLLMService
from pipecat.utils.text.base_text_aggregator import AggregationType
from pipecat.utils.text.simple_text_aggregator import SimpleTextAggregator
from pipecat.workers.runner import WorkerRunner

from hb_voice.app import ServerTurnRealtimeLLMService
from hb_voice.latency import GestureTurnGuardProcessor
from hb_voice.tts import FirstClauseAggregator, ResilientElevenLabsTTSService

REPLIES = (
    "Chào bạn, mình là robot Hạnh Phúc, rất vui được gặp bạn!",
    "Mình thấy một quả bóng màu đỏ, nằm ngay cạnh chân bàn. Bạn muốn chơi không?",
    "Con voi là loài vật rất to, có cái vòi dài để uống nước và hái lá cây.",
    "Bầu trời màu xanh vì ánh sáng mặt trời bị không khí tán xạ, và màu xanh tán xạ nhiều nhất.",
    "Hai cộng ba bằng năm. Bạn tính giỏi lắm!",
    "Ngày xưa có một chú thỏ con sống trong rừng, chú rất thích ăn cà rốt.",
    "Mình không nhìn rõ lắm, bạn giơ gần lại giúp mình nhé.",
    "Để ngủ ngon thì bạn nên tắt tivi sớm, uống một chút nước ấm rồi nằm thư giãn.",
)


async def words_until_first_chunk(aggregator, text):
    seen = ""
    for word in text.split(" "):
        seen += (" " if seen else "") + word
        async for _ in aggregator.aggregate((" " if seen != word else "") + word):
            return len(seen.split())
    return len(text.split())


async def flush_times(turns=100):
    llm = ServerTurnRealtimeLLMService(
        api_key="offline", guard_gesture_text=False,
        settings=OpenAIRealtimeLLMService.Settings(
            model="offline", system_instruction="offline",
            session_properties=rt.SessionProperties(output_modalities=["text"])))
    tts = ResilientElevenLabsTTSService(
        api_key="offline", settings=ResilientElevenLabsTTSService.Settings(voice="offline"))
    llm._connect, llm.send_client_event, tts._connect = AsyncMock(), AsyncMock(), AsyncMock()
    worker = PipelineWorker(Pipeline([
        GestureTurnGuardProcessor(lambda enabled: None),
        LLMUserAggregator(LLMContext(), _realtime_service_mode=True), llm, tts]), idle_timeout_secs=0)
    runner = WorkerRunner(handle_sigint=False, handle_sigterm=False)
    await runner.add_workers(worker)
    running = asyncio.create_task(runner.run())
    await asyncio.sleep(0.5)
    times = []
    try:
        for _ in range(turns):
            for _ in range(50):  # one second of queued microphone audio
                await worker.queue_frame(InputAudioRawFrame(b"\0" * 960, 24000, 1))
            began = time.perf_counter()
            if not await worker.flush_pipeline(timeout=3.0):
                raise RuntimeError("pipeline did not drain")
            times.append((time.perf_counter() - began) * 1000)
    finally:
        await worker.cancel()
        await running
    return times


async def main():
    logger.remove()
    times = sorted(await flush_times())
    waits = {}
    for name, cls in (("sentence", SimpleTextAggregator), ("clause", FirstClauseAggregator)):
        waits[name] = [await words_until_first_chunk(cls(aggregation_type=AggregationType.SENTENCE), text)
                       for text in REPLIES]
    print(json.dumps({
        "ptt_flush_ms": {"n": len(times), "p50": round(statistics.median(times), 2),
                         "p95": round(times[int(len(times) * .95) - 1], 2), "max": round(times[-1], 2)},
        "words_before_first_tts_text": {name: {"each": w, "median": statistics.median(w)}
                                        for name, w in waits.items()},
    }, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
