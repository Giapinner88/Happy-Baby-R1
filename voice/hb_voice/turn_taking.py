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
import re
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np
from loguru import logger
from pipecat.audio.utils import create_stream_resampler

from .camera_consent import agrees
from .request_end import CLOSED, HUM, moves_robot, said_in_full
from .talk_over import Heard, is_listening, loudness, nothing_said, words
from .turn_wire import Turn, TurnWire

RATE = 16000
WINDOW = 512  # samples; the only size Silero takes at 16 kHz
WINDOW_S = WINDOW / RATE
SERVER_RATE = 24000
START_WINDOWS = 3  # 96 ms of speech opens a turn or goes on with one; "dừng" and "ừ" are longer
START_PROBABILITY, STAY_PROBABILITY = 0.5, 0.35
FAINT_PROBABILITY, FAINT_PEAK = 0.15, 100  # perhaps a voice: a tool that waits is asked for again with this sound
# Of the loudness of this turn: less is the room or a motor, and every tool was asked for twice. Around a movement its words are still looked at,
# for a stop alone, see TurnWire.overhear().
FAINT_SHARE = 0.08
QUIET_PREPARE_S = 0.3  # a quiet microphone prepares its answer later, so that a click or a far voice does not
# Only for how long a tool waits: the last word of a finished question or order. When the person has finished is judged in request_end.py.
_LAST_WORD = re.compile(r"\b(?:không|chưa|gì|nào|đâu|ai|mấy|sao|vậy|thế|đi|nhé|nha|nhá|ạ|nhỉ|hả|với|nó|đó|đấy)\W*$", re.IGNORECASE)
PREROLL_S = 0.5
JUDGED_S = 8
MODEL_TIMEOUT_S = 0.3
FIRST_SOUND_WAIT_S = 0.3
TRANSCRIPT_WAIT_S = 1.5  # after an interruption, to know whether anything was said
# The person wears the microphone, so people around them are much quieter. Below the floor a sound opens no turn. It is
# still searched for a stop order, and soon after speech any voice counts (`near`).
VOICE_SHARE = 0.2    # of the loudness of the person's last turns: 14 dB less is somebody else
ASIDE_PAUSE_S, ASIDE_S = 0.3, 2.5
FAINT_ASIDE_S = 2.0  # with the half second before it: a motor that never pauses may not hold a tool back for longer
SHORTEST_S = 0.12  # the server refuses less than 0.1 s
VOICE_KEPT_S = 60.0
BLANK_KEPT_S = 20.0  # turns in which nothing was understood, at least two, show how loud the background is
MAX_FLOOR = 4
VAD_FAILURES = 3  # in a row, then loudness decides for the rest of the session


@dataclass(frozen=True)
class Rules:
    prepare_s: float | None  # ask this early and hold the answer; None: ask at the end
    merge: bool              # speech after the end, before the robot talks, belongs to the same turn
    # Silence that ends a turn, by what the model says; `unknown_s` also bounds a model that is slow or broken.
    complete_s: float
    # The words say themselves that they are over, and the robot will only talk or look. The longest pause inside a sentence in the two robot
    # tests of 2026-12-23 was 0.83 s, so this can be too soon. Then nothing was heard yet: the sound needs the server's words, too, and until
    # the first sound whoever goes on is still in the same turn (_goes_on). An order waits for `unknown_s`.
    closed_s: float
    unknown_s: float
    incomplete_s: float
    # The words are a whole request that may still go on: "18 nhân 18 ... cộng 5", "tìm cái ghế ... màu đỏ".
    may_go_on_s: float
    action_silence_s: float = 1.5
    uncertain_action_silence_s: float = 2.5
    merge_window_s: float = 8.0
    max_turn_s: float = 20.0
    probe_s: float = 5.0  # speech without a pause: look for a stop order in it this often
    # Against runaway loops and rate limits, not to save money.
    max_prepared_per_turn: int = 8
    max_prepared_per_minute: int = 40


# s3 may wait longer for the end: the model needs 0.5 to 1.2 s for its first word in any case.
STRUCTURES = {
    "s1": Rules(prepare_s=None, merge=False, complete_s=0.4, closed_s=0.7, unknown_s=0.7, incomplete_s=1.2, may_go_on_s=0.95),
    "s2": Rules(prepare_s=None, merge=True, complete_s=0.4, closed_s=0.55, unknown_s=0.7, incomplete_s=1.2, may_go_on_s=0.95),
    "s3": Rules(prepare_s=0.2, merge=True, complete_s=0.6, closed_s=0.55, unknown_s=0.85, incomplete_s=1.3, may_go_on_s=1.1),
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

    async def __call__(self, pcm: bytes) -> list[tuple[bool, bool, bool]]:
        """(loud and clear enough to start a turn, enough to stay in one, perhaps a voice) for each window."""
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
                return [(v >= START_PROBABILITY and p >= self._floor, v >= STAY_PROBABILITY,
                         v >= FAINT_PROBABILITY and p >= FAINT_PEAK)
                        for v, p in zip(values, peaks)]
            except Exception as error:
                self.failures += 1
                logger.error("Voice detection failed ({} in a row), using loudness: {!r}", self.failures, error)
        loud = [p >= max(self._floor, 300) for p in peaks]
        return [(value, value, value or p >= max(self._floor // 4, FAINT_PEAK)) for value, p in zip(loud, peaks)]

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


class TurnTaker:
    def __init__(self, rules: Rules, service, *, min_speech_peak: int = 0, model_path: str | None = None,
                 judge=None, detector: SpeechDetector | None = None, on_merge=None, on_end=None,
                 on_cut=None, ears=None) -> None:
        self.rules = rules
        self._service = service  # ServerTurnRealtimeLLMService
        self.wire = TurnWire(service)
        self.wire.ears, self.wire.recheck, self.wire.taken_back = ears, self._recheck, self._take_back  # LocalWords
        self._model_path = model_path
        self._judge = judge
        self._detector = detector or SpeechDetector(min_speech_peak)
        self._on_merge, self._on_end, self._on_cut = on_merge, on_end, on_cut
        self.judged = lambda person: None  # TalkOver.judged
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="hb-turn-judge")
        self._judging: asyncio.Future | None = None
        self._loading: asyncio.Task | None = None
        self._loading_ears: asyncio.Task | None = None
        self._prepared_at: deque[float] = deque(maxlen=rules.max_prepared_per_minute)
        self._turn: Turn | None = None  # HEARING or ASKED; None is IDLE
        self._asked = False
        self._overheard: Turn | None = None  # a faint sound after its order was looked at already: once, or a noisy room holds every order up
        self._back: Turn | None = None  # a faint voice took its order back: to be asked again with that voice
        self._beside: Turn | None = None  # the turn whose answer goes on although sound went on past its limit
        self._cut: tuple | None = None  # (answer that this turn cut off, the part of it that was heard)
        self._speaking = False  # Pipecat was told that the person started and not yet that they stopped
        self.worn = False  # the microphone is worn by the person who talks to the robot
        self._least = min_speech_peak
        self._ended_turns: deque[tuple[float, Turn]] = deque(maxlen=8)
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
        if self.wire.ears is not None:  # nobody waits for it: until it is ready the turns end as without it
            self._loading_ears = asyncio.create_task(self.wire.ears.load())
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
        self._turn, self._beside, self._asked, self._speaking, self._cut = None, None, False, False, None
        self._forget_audio()
        self.wire.reset()
        self.wire.silent()

    def close(self) -> None:
        self.wire.reset()
        if self._loading is not None:
            self._loading.cancel()
        self._pool.shutdown(wait=False, cancel_futures=True)
        if self.wire.ears is not None:
            self.wire.ears.close()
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
        self.wire.speech_pending = False
        self._faint, self._faint_quiet_s, self._doubt = 0, 0.0, False  # perhaps the person still spoke after the question was sent
        self._aside: bytearray | None = None  # a voice under the floor, and how long it has lasted
        self._aside_s = self._aside_quiet_s = 0.0
        self._aside_loud = False  # louder than the room, so it may be a voice under the floor

    # ------------------------------------------------------------------ the microphone
    async def hear(self, audio: bytes, *, buffered: bool = False) -> None:
        """One chunk from the open microphone, 24 kHz mono PCM16."""
        if not self.wire.on:  # the models are still loading
            return
        peak = int(np.abs(np.frombuffer(audio, np.int16).astype(np.int32)).max(initial=0))
        low = peak < self.floor()
        pcm = await self._resampler.resample(audio, SERVER_RATE, RATE)
        # Quiet starts can take longer to clear the mic floor. Keep the extra
        # context only while idle, never across a previous turn or a mute.
        lead = PREROLL_S
        if self._turn is None and self.wire.current is None and self._duplex_preparation():
            lead = 1.0
        self._recent = (self._recent + audio)[-int(lead * SERVER_RATE) * 2:]
        self._heard = (self._heard + pcm)[-JUDGED_S * RATE * 2:]
        hearing = self._turn is not None and not self._asked
        started = aside = quiet = False
        # Only for the worn microphone: there the person is much louder than everything else.
        room = self.worn and self._asked and self._turn is not None and peak < FAINT_SHARE * self._turn.loud
        for start, stay, *faint in await self._detector(pcm):
            quiet = quiet or any(faint)
            self._faint = self._faint + 1 if any(faint) and not room else 0
            if self._asked and self._faint >= START_WINDOWS:
                self._doubt = True
                self._faint_quiet_s = 0.0
                if self._turn is not None and self._turn.reheard:
                    self._turn.refused, self._turn.final = True, False
            elif not self._faint:
                self._faint_quiet_s += WINDOW_S
            if start and low:
                start, aside = False, True
            # Soon after speech the same voice may go on too quietly to open a turn: "... à thôi đừng".
            near = self._turn is not None and self._asked and self._silence_s < self._action_silence_s()
            if start or (stay and (hearing or near or self._run)):
                self._run += 1
                self._words += 1
                started = started or self._run >= START_WINDOWS
                if hearing:
                    self._silence_s, self._verdict, self._judged = 0.0, None, False
            else:
                self._run = 0
                self._silence_s += WINDOW_S
        # What is as faint as the room holds back an order, but nothing else.
        self.wire.speech_pending = bool(self._faint or self._run or self._aside is not None and (self._aside_loud or not self.wire.body_runs))
        turn = self._turn
        if hearing or started:
            self._aside, self._aside_s = None, 0.0
        else:
            await self._listen_aside(audio, aside, quiet and (self.wire.body_runs or room and self._overheard is not turn and self.wire.about_to_move(turn)))
        if turn is None:
            if started:
                await self._open()
            elif self._silence_s >= 10.0:
                self._silence_s = 0.0
                self._detector.reset()  # its memory of a long noise is not worth keeping
            return
        turn.audio += audio
        if buffered:
            if not self._asked:
                await self._service.send_turn_audio(audio)
            self._silence_s = 0.0  # action silence must be heard live
            return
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
                self._faint, self._doubt = 0, False
                turn.loud = loudness(bytes(turn.audio), SERVER_RATE)
                await self.wire.ask(turn, paused=self._silence_s > 0)
        await self._silence(turn)

    async def _listen_aside(self, audio: bytes, voice: bool, faint: bool) -> None:
        """A voice under the floor, or `faint` as the room around a movement: when it pauses, only a stop order in it counts."""
        seconds = len(audio) / 2 / SERVER_RATE
        self._aside_loud = voice or self._aside_loud and (faint or self._aside is not None)
        voice = voice or faint and not self._aside_loud
        if self._aside is None:
            self._aside_s = self._aside_s + seconds if voice else 0.0
            if self._aside_s >= SHORTEST_S:
                self._aside, self._aside_quiet_s = bytearray(self._recent), 0.0
            return
        self._aside += audio
        self._aside_quiet_s = 0.0 if voice else self._aside_quiet_s + seconds
        if self._aside_quiet_s >= ASIDE_PAUSE_S or len(self._aside) / 2 / SERVER_RATE >= (ASIDE_S if self._aside_loud else FAINT_ASIDE_S):
            sound, self._aside, self._aside_s = self._aside, None, 0.0
            if self._aside_loud:
                self._aside_loud = False
                await self._check_sound(sound)
                return
            waits = self._turn is not None and self._asked and self.wire.about_to_move(self._turn)
            self._overheard = self._turn if waits else self._overheard
            await self.wire.overhear(Turn(audio=bytearray(sound), holds=waits))

    def floor(self) -> float:
        """How loud a sound must be to come from the person."""
        base = self._least
        if not self.worn:
            return base
        now = time.monotonic()
        heard = [(now - at, turn) for at, turn in self._ended_turns if turn.text is not None]
        voice = max((turn.loud for age, turn in heard if turn.text.strip() and age < VOICE_KEPT_S), default=0.0)
        blank = [turn.loud for age, turn in heard if not turn.text.strip() and age < BLANK_KEPT_S]
        return min(max(base, VOICE_SHARE * voice, 1.2 * max(blank) if len(blank) > 1 else 0), MAX_FLOOR * base)

    def _note_loudness(self, turn: Turn) -> None:
        turn.loud = loudness(bytes(turn.audio), SERVER_RATE)
        if all(turn is not known for _, known in self._ended_turns):
            self._ended_turns.append((time.monotonic(), turn))

    async def _silence(self, turn: Turn) -> None:
        """What the silence heard so far allows."""
        if turn is self._back:
            self._back = None
            await self._goes_on(turn)
            return
        if not turn.confirmed:
            self._judge_pause()
            if not self._run and self._ended():
                if self.wire.order_waits and self._cut is None and not await self._has_words(turn):
                    return
                if self._cut is None or await self._was_a_person(turn):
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
        if turn.refused and turn.text is not None and not turn.text.strip():
            self._turn, self._asked = None, False
            return
        self._judge_pause()
        if (not turn.final or turn.calls or turn.gesture) and not self.wire.speech_pending and self._silence_s >= self._action_silence_s():
            if self._doubt and (turn.calls or turn.gesture) and not turn.refused and not turn.reheard:
                if self._faint_quiet_s >= self.rules.complete_s:
                    await self._hear_again(turn)
            elif not self._doubt or turn.refused or turn.reheard or not self.wire.may_act(turn):
                turn.refused |= self._doubt and turn.reheard
                await self.wire.allow_actions(turn)
        settled = turn.final or turn.refused
        if settled and (turn.acted or turn.spoken or self._silence_s >= self.rules.merge_window_s):
            self._turn = None

    def _may_prepare(self, turn: Turn) -> bool:
        if self.rules.prepare_s is None or self._silence_s < self.rules.prepare_s:
            return False
        if self._beside is not None and not self._words:
            return False
        if self.worn and self._silence_s < QUIET_PREPARE_S and loudness(turn.audio, SERVER_RATE) < MAX_FLOOR * self._least:
            return False
        return turn.prepared < self.rules.max_prepared_per_turn and self._may_ask_early()

    def _may_probe(self) -> bool:
        return self._since_ask_s >= self.rules.probe_s and self._may_ask_early()

    def _may_ask_early(self) -> bool:
        now = time.monotonic()
        busy = len(self._prepared_at) == self._prepared_at.maxlen and now - self._prepared_at[0] < 60.0
        return not busy and now >= self.wire.quiet_until

    def _action_silence_s(self) -> float:
        if self._verdict is not None and self._verdict >= 0.50:
            return self.rules.action_silence_s
        if self._ends_like_a_request():
            return self.rules.action_silence_s
        return self.rules.uncertain_action_silence_s

    def _duplex_preparation(self) -> bool:
        return self.rules.prepare_s is not None and getattr(self._judge, "is_duplex", False)

    def _known_words(self) -> str:
        """The words of the whole utterance, or "". Whoever has gone on twice already is not hurried by them."""
        turn = self._turn
        return turn.text or "" if self._asked and turn is not None and turn.prepared < 3 else ""

    def _ends_like_a_request(self) -> bool:
        text = self._known_words()
        return bool(text) and bool(_LAST_WORD.search(text) or agrees(text) and not HUM.fullmatch(text))

    def _first_words(self) -> str:
        """The same, and until the server's words are there those that were read here. Only for the end of the turn, never for a tool."""
        turn = self._turn
        if self._asked and turn is not None and turn.text is None and turn.prepared < 3:
            return turn.local_text or ""
        return self._known_words()

    def _recheck(self, turn: Turn) -> bool:
        """The server's words are there. When the words read here have ended the turn, and these say that it may go on, it stays open for
        the rest of its silence, unless something of the answer is on its way to the speaker."""
        ended, turn.ended_here = turn.ended_here, False
        opened = ended and turn is self._turn and bool(turn.text.strip()) and not self._ended() and self.wire.reopen(turn)
        if opened:
            logger.info("The server's words end later than the local ones: the turn is open again after {:.2f}s", self._silence_s)
        return opened

    def _take_back(self, turn: Turn) -> bool:
        """Its order is refused already. The answer should be one to all that was said, so the whole is asked again, by the task of the microphone:
        then no sound is sent twice."""
        again = turn is self._turn and self._asked and self.rules.merge and not (turn.spoken or turn.acted)
        if again:
            self._back = turn
        return again

    def _ended_at_s(self) -> float:
        by_sound, words = self._ended_by_sound_s(), self._first_words()
        whole = said_in_full(words)
        if whole is None:
            return by_sound
        if whole != CLOSED:
            return min(by_sound, self.rules.may_go_on_s)
        only_talk = not (moves_robot(words) or self.wire.acting or self.wire.words_first())
        return min(by_sound, self.rules.closed_s if only_talk else self.rules.unknown_s)

    def _ended_by_sound_s(self) -> float:
        if self._verdict is None:
            return self.rules.unknown_s
        threshold = self._judge.threshold
        if self._duplex_preparation():
            # In speculative mode the answer may already be waiting. A marginal
            # score gives almost no time to resume before playback starts.
            margin = self._verdict - threshold
            repeated = self._turn is not None and self._turn.prepared >= 3
            if repeated and margin < -0.10:
                return max(self.rules.incomplete_s, 2.4)
            if margin < 0.20:
                return max(self.rules.incomplete_s, 1.65) if repeated else self.rules.incomplete_s
        return self.rules.complete_s if self._verdict >= threshold else self.rules.incomplete_s

    def _ended(self) -> bool:
        return self._silence_s >= self._ended_at_s()

    def _judge_pause(self) -> None:
        """Once per pause, in the model's own thread; its answer counts only while the pause lasts."""
        if self._judge is None or self._judged or self._silence_s < self._judge.after_s:
            return
        if self._judging is not None and not self._judging.done():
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
        sound = self.wire.unasked_sound()
        self._turn, self._asked, self._words = Turn(audio=bytearray(sound + self._recent), gap=bool(sound)), False, self._run
        self._heard = self._heard[-int(PREROLL_S * RATE) * 2:]
        self._silence_s, self._verdict, self._judged = 0.0, None, False
        self.wire.hearing = True
        if self.wire.current is not None:
            await self.wire.put_by(self.wire.current)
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
        self._asked, self.wire.hearing, self._overheard = False, self._beside is None, None
        self._faint, self._doubt = 0, False  # the whole utterance is sent again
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

    async def _hear_again(self, turn: Turn) -> None:
        """A tool is about to start, but there was a faint sound after the question. Once per turn, ask with it."""
        logger.info("Asking again before a tool starts: there was a faint sound after the question")
        turn.reheard, self._doubt, turn.merged = True, False, True
        self._silence_s, self._verdict, self._judged = 0.0, None, False
        self.wire.hearing = True
        await self.wire.withdraw(turn, question=True)
        if self._on_merge:
            await self._on_merge()
        await self._person(True)
        await self._service.send_turn_audio(bytes(turn.audio))
        await self._person(False)
        self.wire.hearing = False
        await self.wire.ask(turn)

    async def _person(self, speaking: bool) -> None:
        """Every start that Pipecat sees gets its stop: until then it keeps back the results of tools."""
        if speaking or self._speaking:
            self._speaking = speaking
            await (self._service.user_started() if speaking else self._service.user_stopped())

    async def _end(self, turn: Turn) -> None:
        logger.info("Turn ended after {:.2f}s of silence, complete={}", self._silence_s, self._verdict)
        turn.ended_here = turn.text is None and self._silence_s < self._ended_by_sound_s()
        self._note_loudness(turn)
        quiet = self.worn and turn.loud < MAX_FLOOR * self._least
        turn.await_text = quiet and turn.text is None
        blank = quiet and turn.text is not None and not turn.text.strip()
        await self._take_over()
        self.wire.hearing = False
        asked, self._asked = self._asked, True
        if self._on_end:
            self._on_end()
        await self._person(False)
        results = await self._service.send_results()
        if blank:  # no words were understood in a quiet sound: no answer to it
            turn.confirmed = turn.refused = True
            await self.wire.drop(turn)
            return
        self.wire.confirm(turn)
        if results and asked:  # the prepared answer has not seen the newly sent results
            await self.wire.answer_results()
        if not asked:
            await self.wire.ask(turn)
        elif not self.wire.has_answer(turn):  # the prepared one failed on the server
            await self.wire.ask(turn, commit=False)

    # ------------------------------------------------------------------ the robot talks
    def robot_talks(self) -> None:
        """The microphone goes to the detector of interruptions, not to hear()."""
        current = self.wire.current
        if current is not None and current.confirmed and self.wire.has_answer(current):
            current.spoken = True
        if self._turn is not None and not self._asked:
            self._turn.refused = True  # what is said under the robot's voice may not reach this turn

    @property
    def doubtful(self) -> bool:
        """Perhaps the person still spoke after the question was sent."""
        return self._doubt

    async def quiet_beside(self, seconds: float) -> None:
        """The robot says "Ok, có liền nha!" while the call still waits for the person's silence. The detector hears nobody beside
        that sentence, so the silence goes on, or the sentence would delay the very thing that it announces."""
        turn = self._turn
        if turn is not None and self._asked and (turn.taken or self.wire.over_older_answer(turn)) and turn.confirmed and not (turn.final or turn.refused or self._doubt):
            self._silence_s += seconds
            if self._silence_s >= self._action_silence_s() and not self.wire.speech_pending:
                await self.wire.allow_actions(turn)

    async def interrupted(self, audio: bytes, heard: Heard) -> None:
        """A person speaks over the robot, which is silent now. audio: 24 kHz, from before their first word."""
        answer, turn = self.wire.saying(heard.start), self.wire.current
        begun = b""
        if self._turn is not None and not self._asked:  # the sentence began before the robot talked
            await self.wire.clear()
            if self._words >= START_WINDOWS:
                begun = bytes(self._turn.audio)
        self._beside, self._cut = None, None
        same = (answer is not None and answer.turn is turn and self.wire.answers_first(answer) and self.rules.merge
                and heard.count == 0 and heard.intact and not begun
                and turn.confirmed and not (turn.acted or turn.refused or turn.stopped_early or answer.from_word)
                and not self.wire.has_run(turn))
        text = "" if same or answer is None else " ".join(answer.text.split()[:answer.from_word + heard.count])
        logger.info("Interrupted after {:.1f}s, same sentence={}, begun before={}, whole={}, heard {!r}",
                    heard.seconds, same, bool(begun), heard.intact, text)
        if self._on_cut:
            self._on_cut(text, answer.text if answer is not None else "")
        self._forget_audio()
        self._run = START_WINDOWS
        if same:
            turn.spoken = False
            turn.audio += audio
            self._turn, self._asked = turn, True
            await self._goes_on(turn)
        else:
            if answer is not None:
                await self.wire.cut(answer, heard.count)
            self._recent = bytearray(begun + audio)
            await self._open()
            # "đừng" may be missing. That refused four clear orders to point on 2026-12-23, so only a walk is asked back for it.
            self._turn.gap |= bool(begun) or not heard.intact
            if answer is not None:
                self._cut = answer, text
        self._heard = bytearray(await create_stream_resampler(quality="QQ").resample(audio, SERVER_RATE, RATE))

    async def murmur(self, audio: bytes) -> None:
        """A sound over the robot's voice that was too short to stop it, but not for being a stop order."""
        if not self.wire.on or len(audio) / 2 / SERVER_RATE < SHORTEST_S:
            return
        if self._turn is not None and not self._asked:
            self._turn.audio += audio  # a cue over the person's sentence
            await self._service.send_turn_audio(audio)
        else:
            await self._check_sound(audio)

    async def _check_sound(self, audio: bytes) -> None:
        current = self.wire.current
        holds = current is not None and self.wire.may_act(current)
        await self.wire.listen_in(Turn(audio=bytearray(audio), holds=holds))

    async def _has_words(self, turn: Turn) -> bool:
        """An order waits since a sound came over the end of its silence. Without words in that sound the order begins now. On 2026-12-24
        "đi đến cái ghế" was lost like this, without a word, in the last second of the walk before."""
        if not self._asked:
            self._asked, self.wire.hearing = True, False
            await self.wire.ask(turn)
        if turn.text is None:
            return self._silence_s >= self._ended_at_s() + TRANSCRIPT_WAIT_S
        if words(turn.text):
            return True
        self._note_loudness(turn)
        self._turn, self._asked, self._beside = None, False, None
        turn.confirmed = turn.refused = True
        await self.wire.withdraw(turn, question=True)
        self.wire.hearing = False
        await self._person(False)
        if await self._service.send_results():
            self.wire.missed = True
        await self.wire.run_kept(back=True)
        await self.wire.answer_missed()
        return False

    async def _was_a_person(self, turn: Turn) -> bool:
        """The interruption is over. Wait for its text; if nothing was said, the robot goes on where it was."""
        if not self._asked:
            self._asked, self.wire.hearing = True, False
            await self.wire.ask(turn)
        if turn.text is None and self._silence_s < self._ended_at_s() + TRANSCRIPT_WAIT_S:
            return False
        (answer, heard), self._cut = self._cut, None
        if turn.text is None:
            return True
        if not nothing_said(turn.text, answer.text, heard):
            self.judged(True)
            return True
        if not is_listening(turn.text):
            self.judged(False)
        self._note_loudness(turn)
        # On 2026-12-24 three such sounds in a row each made it go on. Whoever cuts it twice wants to speak.
        wordless = not words(turn.text or "")
        silent = answer.went_on and wordless and not self.wire.waits_for_call(answer)
        logger.info("Nothing was said ({!r}), the robot {}: {:.2f}s of sound in {:.2f}s, loudness {:.0f}, floor {:.0f}", turn.text,
                    "stays silent and listens" if silent else "goes on", self._words * WINDOW_S,
                    len(turn.audio) / 2 / SERVER_RATE, turn.loud, self.floor())
        self._turn, self._asked = None, False
        turn.confirmed = turn.refused = True
        await self.wire.withdraw(turn, question=True)
        self.wire.current = answer.turn
        if silent:  # what was heard of the answer is already written down
            await self._person(False)
            return False
        answer.went_on = answer.went_on or wordless
        rest = await self.wire.restore(answer)
        await self._person(False)
        if not rest:
            # The answer was still being written, or a call waited for the end of its sentence.
            if self._on_cut:
                self._on_cut(None)
            self._turn, self._asked, self._silence_s = answer.turn, True, 0.0
            answer.turn.spoken = answer.turn.final = False
            answer.turn.went_on = answer.went_on
            await self.wire.ask(answer.turn, commit=False)
            return False
        spoken, first = answer.text.split(), len(heard.split())
        while 0 < first < len(spoken) and spoken[first - 1][-1] not in ".,!?:;…":
            first -= 1  # from the beginning of the clause
        if first < len(spoken):
            if self._on_cut:
                self._on_cut(None)
            answer.from_word, answer.voiced = first, True
            await self._service.say(" ".join(spoken[first:]))
        return False

    async def mic_closed(self, *, by_voice: bool) -> None:
        """Nothing is heard from here on. by_voice: because the robot talks, so the microphone comes back."""
        turn = self._turn
        if by_voice:
            if self.wire.current is not None and self.wire.current.confirmed:
                self.wire.current.spoken = True
        else:
            self._cut = None
            current = self.wire.current
            if current is not None:
                current.refused, current.final = True, False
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
        turn.refused = True
        turn.final = False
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
        self._turn, self._beside, self._asked, self.wire.hearing, self._cut = None, None, False, False, None
        self._forget_audio()
        if turn is not None:
            turn.confirmed = True
            turn.refused = turn.refused or not over  # a task from an earlier turn may still report and be answered
            await self.wire.withdraw(turn, question=not turn.acted and not turn.spoken)
        self.wire.missed = False
        await self._person(False)
