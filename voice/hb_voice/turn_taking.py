"""Decide on the robot when the person has finished speaking (hands-free only).

              speech                 pause of prepare_s (s3) or the end (s1, s2)
      IDLE ------------> HEARING ----------------------------------------------> ASKED
        ^                   ^      commit + response.create, answer held           |
        |                   |                                                      |
        |                   +--- speech goes on: withdraw the answer and the ------+
        |                        question, send the whole utterance again          |
        +--- the robot talked, a tool ran, or merge_window_s passed ---------------+

In ASKED three things follow from silence the microphone really heard:
  the end is confirmed  -> the answer goes to TTS
  action_silence_s      -> tool calls may run
  speech before that    -> neither has happened, so both can be dropped

Silence is counted in audio, not on a clock, so a slow event loop never looks like a pause.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np
from loguru import logger
from pipecat.audio.utils import create_stream_resampler
from pipecat.frames.frames import OutputAudioRawFrame
from pipecat.processors.frame_processor import FrameProcessor

from .turn_wire import Turn, TurnWire

RATE = 16000
WINDOW = 512  # samples; the only size Silero takes at 16 kHz
WINDOW_S = WINDOW / RATE
SERVER_RATE = 24000
START_WINDOWS = 3  # 96 ms of speech opens a turn or goes on with one; "dừng" and "ừ" are longer
START_PROBABILITY, STAY_PROBABILITY = 0.5, 0.35
PREROLL_S = 0.5
JUDGED_S = 8
MODEL_TIMEOUT_S = 0.3
FIRST_SOUND_WAIT_S = 0.3
VAD_FAILURES = 3  # in a row, then loudness decides for the rest of the session


@dataclass(frozen=True)
class Rules:
    prepare_s: float | None  # ask this early and hold the answer; None: ask at the end
    merge: bool              # speech after the end, before the robot talks, belongs to the same turn
    # Silence that ends a turn, by what the model says; `unknown_s` also bounds a model that is slow or broken.
    complete_s: float
    unknown_s: float
    incomplete_s: float
    action_silence_s: float = 1.5
    merge_window_s: float = 8.0
    max_turn_s: float = 20.0
    probe_s: float = 5.0  # speech without a pause: look for a stop order in it this often
    # Against runaway loops and rate limits, not to save money.
    max_prepared_per_turn: int = 8
    max_prepared_per_minute: int = 40


# s3 may wait longer for the end: the model needs 0.5 to 1.2 s for its first word in any case.
STRUCTURES = {
    "s1": Rules(prepare_s=None, merge=False, complete_s=0.4, unknown_s=0.7, incomplete_s=1.2),
    "s2": Rules(prepare_s=None, merge=True, complete_s=0.4, unknown_s=0.7, incomplete_s=1.2),
    "s3": Rules(prepare_s=0.2, merge=True, complete_s=0.6, unknown_s=0.85, incomplete_s=1.3),
}


def experiment_from_env() -> tuple[Rules | None, str | None]:
    """(rules, or None for the server's own turn detection; model path). Only for the comparison of structures.

    HB_TURN_MODEL=none runs without the model: every pause then counts as `unknown_s`.
    """
    name = os.environ.get("HB_TURN_STRUCTURE", "").strip() or "s0"
    if name != "s0" and name not in STRUCTURES:
        raise ValueError(f"HB_TURN_STRUCTURE must be s0, {', '.join(STRUCTURES)}, not {name!r}")
    return STRUCTURES.get(name), os.environ.get("HB_TURN_MODEL", "").strip() or None


class SpeechDetector:
    """Speech or not, per 32 ms window. Loudness takes over when the VAD fails."""

    def __init__(self, floor: int, model=None) -> None:
        self._floor = floor
        self._model = model
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="hb-vad")
        self._rest = np.zeros(0, np.int16)
        self.failures = 0

    def load(self) -> None:
        if self._model is None:
            from importlib import resources

            from pipecat.audio.vad.silero import SileroOnnxModel

            self.failures = 0
            self._model = SileroOnnxModel(str(resources.files("pipecat.audio.vad.data") / "silero_vad.onnx"))

    def reset(self) -> None:
        self._rest = np.zeros(0, np.int16)
        self._fresh = True

    _fresh = True

    def _probabilities(self, windows, fresh: bool) -> list[float]:
        if fresh:
            self._model.reset_states()
        return [float(np.asarray(self._model(w.astype(np.float32) / 32768.0, RATE)).reshape(-1)[0]) for w in windows]

    async def __call__(self, pcm: bytes) -> list[tuple[bool, bool]]:
        """(loud and clear enough to start a turn, enough to stay in one) for each window."""
        samples = np.concatenate([self._rest, np.frombuffer(pcm, np.int16)])
        count = len(samples) // WINDOW
        windows = [samples[i * WINDOW:(i + 1) * WINDOW] for i in range(count)]
        self._rest = samples[count * WINDOW:]
        if not windows:
            return []
        peaks = [int(np.abs(w.astype(np.int32)).max()) for w in windows]
        if self.failures < VAD_FAILURES:
            fresh, self._fresh = self._fresh, False
            try:
                values = await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(
                    self._pool, self._probabilities, windows, fresh), MODEL_TIMEOUT_S)
                if not all(0.0 <= v <= 1.0 for v in values):
                    raise ValueError("VAD probability out of range")
                self.failures = 0
                return [(v >= START_PROBABILITY and p >= self._floor, v >= STAY_PROBABILITY)
                        for v, p in zip(values, peaks)]
            except Exception as error:
                self.failures += 1
                logger.error("Voice detection failed ({} in a row), using loudness: {!r}", self.failures, error)
        loud = [p >= max(self._floor, 300) for p in peaks]
        return [(value, value) for value in loud]

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


class TurnTaker:
    def __init__(self, rules: Rules, service, *, min_speech_peak: int = 0, model_path: str | None = None,
                 judge=None, detector: SpeechDetector | None = None, on_merge=None, on_end=None) -> None:
        self.rules = rules
        self._service = service  # ServerTurnRealtimeLLMService
        self.wire = TurnWire(service)
        self._model_path = model_path
        self._judge = judge
        self._detector = detector or SpeechDetector(min_speech_peak)
        self._on_merge, self._on_end = on_merge, on_end
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="hb-turn-judge")
        self._judging: asyncio.Future | None = None
        self._loading: asyncio.Task | None = None
        self._prepared_at: deque[float] = deque(maxlen=rules.max_prepared_per_minute)
        self._turn: Turn | None = None  # HEARING or ASKED; None is IDLE
        self._asked = False
        self._beside: Turn | None = None  # the turn whose answer goes on although sound went on past its limit
        self._speaking = False  # Pipecat was told that the person started and not yet that they stopped
        self._forget_audio()

    @property
    def merged(self) -> bool:
        """The turn that opened last goes on with the one before it."""
        return self.wire.current is not None and self.wire.current.merged

    # ------------------------------------------------------------------ life cycle
    async def load(self) -> None:
        """Load both models outside the event loop. What does not load is replaced by its fallback."""
        if self._loading is None:
            self._loading = asyncio.create_task(self._load())
        await asyncio.shield(self._loading)

    async def _load(self) -> None:
        try:
            await asyncio.to_thread(self._detector.load)
        except Exception as error:
            self._detector.failures = VAD_FAILURES
            logger.error("Voice detection did not load, using loudness: {!r}", error)
        if self._judge is None and self._model_path != "none":
            def build():
                from .turn_judge import TurnJudge
                judge = TurnJudge(self._model_path)
                judge.complete(bytes(2 * RATE))  # the first run is slow
                return judge
            try:
                self._judge = await asyncio.to_thread(build)
            except Exception as error:
                logger.error("Turn model did not load, silence alone ends a turn: {!r}", error)

    async def listen(self, enabled: bool) -> None:
        """Hands-free was switched on or off, or its microphone changed."""
        await self.mic_closed(by_voice=False)
        if enabled:
            await self.load()
            self.wire.on = True
        else:
            self.wire.silent()

    def disconnected(self) -> None:
        self._turn, self._beside, self._asked, self._speaking = None, None, False, False
        self._forget_audio()
        self.wire.reset()

    def close(self) -> None:
        self.wire.reset()
        if self._loading is not None:
            self._loading.cancel()
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._detector.close()

    def _forget_audio(self) -> None:
        self._recent, self._heard = bytearray(), bytearray()
        self._resampler = create_stream_resampler(quality="QQ")
        self._detector.reset()
        self._run = 0  # speech windows in a row
        self._verdict: float | None = None
        self._judged = False
        self._pause: object | None = None
        self._silence_s = 0.0
        self._since_ask_s = 0.0
        self._words = 0  # speech windows of this turn

    # ------------------------------------------------------------------ the microphone
    async def hear(self, audio: bytes) -> None:
        """One chunk from the open microphone, 24 kHz mono PCM16."""
        if not self.wire.on:  # the models are still loading
            return
        pcm = await self._resampler.resample(audio, SERVER_RATE, RATE)
        self._recent = (self._recent + audio)[-int(PREROLL_S * SERVER_RATE) * 2:]
        self._heard = (self._heard + pcm)[-JUDGED_S * RATE * 2:]
        hearing = self._turn is not None and not self._asked
        started = False
        for start, stay in await self._detector(pcm):
            # Soon after speech the same voice may go on too quietly to open a turn: "... à thôi đừng".
            near = self._asked and self._silence_s < self.rules.action_silence_s
            if start or (stay and (hearing or near or self._run)):
                self._run += 1
                self._words += 1
                started = started or self._run >= START_WINDOWS
                if hearing:
                    self._silence_s, self._verdict, self._judged = 0.0, None, False
            else:
                self._run = 0
                self._silence_s += WINDOW_S
        turn = self._turn
        if turn is None:
            if started:
                await self._open()
            elif self._silence_s >= 10.0:
                self._silence_s = 0.0
                self._detector.reset()  # its memory of a long noise is not worth keeping
            return
        turn.audio += audio
        if self._beside is not None and self._words == 0 and self._silence_s >= self.rules.unknown_s:
            self._beside = self._turn = None  # the sound had just ended
            await self.wire.clear()
            return
        if self._asked:
            if started:
                await self._goes_on(turn)
                return
        else:
            await self._service.send_turn_audio(audio)
            self._judge_pause()
            self._since_ask_s += len(audio) / 2 / SERVER_RATE
            if not turn.confirmed and (self._may_prepare(turn) or self._may_probe()):
                if self._silence_s > 0:
                    await self._take_over()
                turn.prepared += self._silence_s > 0
                self._since_ask_s = 0.0
                self._prepared_at.append(time.monotonic())
                self._asked, self.wire.hearing = True, False
                await self.wire.ask(turn)
        await self._silence(turn)

    async def _silence(self, turn: Turn) -> None:
        """What the silence heard so far allows."""
        if not turn.confirmed:
            self._judge_pause()
            if not self._run and self._ended():
                await self._end(turn)
            elif len(turn.audio) / 2 / SERVER_RATE >= self.rules.max_turn_s:
                logger.warning("Turn cut after {:.0f}s without a pause", self.rules.max_turn_s)
                turn.refused = True
                self._run = 0
                await self._end(turn)
                await self.wire.allow_actions(turn)
                # Noise or one more sentence. It is listened to, for a stop order above all, but it does not take
                # this answer back, or a noisy room would never get one.
                self._beside, self._turn, self._asked, self._words = turn, Turn(), False, 0
                self._silence_s, self._verdict, self._judged = 0.0, None, False
            return
        if not turn.final and not self._run and self._silence_s >= self.rules.action_silence_s:
            await self.wire.allow_actions(turn)
        settled = turn.final or turn.refused
        if settled and (turn.acted or turn.spoken or self._silence_s >= self.rules.merge_window_s):
            self._turn = None

    def _may_prepare(self, turn: Turn) -> bool:
        if self.rules.prepare_s is None or self._silence_s < self.rules.prepare_s:
            return False
        return turn.prepared < self.rules.max_prepared_per_turn and self._may_ask_early()

    def _may_probe(self) -> bool:
        return self._since_ask_s >= self.rules.probe_s and self._may_ask_early()

    def _may_ask_early(self) -> bool:
        now = time.monotonic()
        busy = len(self._prepared_at) == self._prepared_at.maxlen and now - self._prepared_at[0] < 60.0
        return not busy and now >= self.wire.quiet_until

    def _ended(self) -> bool:
        if self._verdict is None:
            return self._silence_s >= self.rules.unknown_s
        return self._silence_s >= (self.rules.complete_s if self._verdict >= self._judge.threshold else self.rules.incomplete_s)

    def _judge_pause(self) -> None:
        """Once per pause, in the model's own thread; its answer counts only while the pause lasts."""
        if self._judge is None or self._judged or self._silence_s < self._judge.after_s or (self._judging is not None and not self._judging.done()):
            return
        self._judged = True
        turn, pause = self._turn, object()
        self._pause = pause
        judging = asyncio.get_running_loop().run_in_executor(self._pool, self._judge.complete, bytes(self._heard))
        self._judging = judging

        def decided(result) -> None:
            if result.cancelled() or result.exception() is not None:
                return
            if self._turn is turn and self._judged and self._pause is pause:
                self._verdict = result.result()
                logger.info("Turn model: complete={} after {:.2f}s of silence", self._verdict, self._silence_s)
        judging.add_done_callback(decided)

    async def quiet(self) -> None:
        """Before the robot's first sound: wait while the microphone may be hearing the start of a word.

        Once the robot talks the microphone is muted. If this is speech, the turn takes the answer back and the
        interruption cancels the caller. If it is a click, the robot talks a few hundredths of a second later.
        """
        waited = 0.0
        while self.wire.on and self._run and waited < FIRST_SOUND_WAIT_S:
            await asyncio.sleep(0.01)
            waited += 0.01

    # ------------------------------------------------------------------ transitions
    async def _take_over(self) -> None:
        """What was heard beside an answer has come to an end, so it counts as a turn like any other."""
        before, self._beside = self._beside, None
        if before is not None:
            self.wire.hearing = True
            await self.wire.withdraw(before, question=False)
            await self._person(True)

    async def _open(self) -> None:
        self._turn, self._asked, self._words = Turn(audio=bytearray(self._recent)), False, self._run
        self._heard = self._heard[-int(PREROLL_S * RATE) * 2:]
        self._silence_s, self._verdict, self._judged = 0.0, None, False
        self.wire.hearing = True
        if self.wire.current is not None:
            await self.wire.withdraw(self.wire.current, question=False)
        self.wire.current = self._turn
        self._since_ask_s = 0.0
        await self._person(True)
        await self._service.send_turn_audio(bytes(self._turn.audio))

    async def _goes_on(self, turn: Turn) -> None:
        """Speech while an answer is out: the same turn if nobody heard or felt anything of it yet."""
        if turn.confirmed and (turn.spoken or turn.acted or not self.rules.merge):
            await self._open()
            return
        self._asked, self.wire.hearing = False, self._beside is None
        self._silence_s, self._verdict, self._judged = 0.0, None, False
        await self.wire.withdraw(turn, question=True)
        logger.info("The person went on: answer withdrawn, confirmed={}", turn.confirmed)
        if turn.confirmed:  # parts of it may be in the pipeline already
            turn.confirmed = turn.final = False
            turn.merged = True
            if self._on_merge:
                await self._on_merge()
            await self._person(True)
        await self._service.send_turn_audio(bytes(turn.audio))

    async def _person(self, speaking: bool) -> None:
        """Every start that Pipecat sees gets its stop: until then it keeps back the results of tools."""
        if speaking or self._speaking:
            self._speaking = speaking
            await (self._service.user_started() if speaking else self._service.user_stopped())

    async def _end(self, turn: Turn) -> None:
        logger.info("Turn ended after {:.2f}s of silence, complete={}", self._silence_s, self._verdict)
        await self._take_over()
        self.wire.hearing = False
        asked, self._asked = self._asked, True
        if self._on_end:
            self._on_end()
        await self._person(False)
        results = await self._service.send_results()
        self.wire.confirm(turn)
        if results and asked:  # otherwise the answer to this turn covers them
            await self.wire.answer_results()
        if not asked:
            await self.wire.ask(turn)
        elif not self.wire.has_answer(turn):  # the prepared one failed on the server
            await self.wire.ask(turn, commit=False)

    async def mic_closed(self, *, by_voice: bool) -> None:
        """Nothing is heard from here on. by_voice: because the robot talks, so the microphone comes back."""
        turn = self._turn
        if by_voice:
            if self.wire.current is not None and self.wire.current.confirmed:
                self.wire.current.spoken = True
        if turn is None:
            if self._recent:
                self._forget_audio()
            return
        silence_s = self._silence_s
        if by_voice and not self._asked:
            # A cue, or audio that got out just before the speech was noticed. The rest of the sentence comes after
            # it, so the turn stays open. Some words are missing, so no tool may run on it.
            if self._recent:
                self._forget_audio()
            turn.refused = True
            return
        if not self._asked:
            logger.info("Unfinished turn dropped: the microphone closed")
            self._beside = None
            self._turn, self.wire.hearing = None, False
            turn.confirmed = turn.final = True  # it asked nothing; what follows is about an earlier turn
            self._forget_audio()
            await self.wire.clear()
            await self._person(False)
            if await self._service.send_results():
                self.wire.missed = True
            await self.wire.answer_missed()
            return
        if by_voice and turn.confirmed:
            # Calls that still wait need the rest of their silence after the robot's sentence.
            if self._recent:
                self._forget_audio()
                self._silence_s = silence_s
            if turn.final or turn.refused:
                self._turn = None
            return
        turn.refused = not turn.final
        self._beside = None
        self._forget_audio()
        self._turn = None
        if not turn.confirmed:
            await self._end(turn)
        await self.wire.allow_actions(turn)

    async def stop(self) -> None:
        """The operator cut this turn: no answer and no action from it."""
        turn = self._turn or self.wire.current
        over = self._turn is None and not (turn is not None and self.wire.has_answer(turn, running=True))
        self._turn, self._beside, self._asked, self.wire.hearing = None, None, False, False
        self._forget_audio()
        if turn is not None:
            turn.confirmed = True
            turn.refused = turn.refused or not over  # a task from an earlier turn may still report and be answered
            await self.wire.withdraw(turn, question=not turn.acted and not turn.spoken)
        self.wire.missed = False
        await self._person(False)


class FirstSoundGuard(FrameProcessor):
    """In front of the speaker: the robot does not start to talk over the first sounds of a word."""

    def __init__(self, turns: TurnTaker, gate) -> None:
        super().__init__()
        self._turns, self._gate = turns, gate

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, OutputAudioRawFrame) and not self._gate.snapshot.voice_speaking:
            await self._turns.quiet()
        await self.push_frame(frame, direction)
