"""Pipecat processor that mirrors assistant audio to the Unitree R1 speaker bridge."""

import asyncio
from collections import deque
import math
import os
import signal
import sys
import time
from array import array
from pathlib import Path

import numpy as np
from loguru import logger

from pipecat.audio.utils import create_stream_resampler
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    CancelFrame,
    EndFrame,
    Frame,
    InterruptionFrame,
    LLMFullResponseStartFrame,
    OutputAudioRawFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from .gate import AudioGate, GateSnapshot


# Bốn tín hiệu phải phân biệt được QUA PHÒNG ỒN, không cần nhìn log.
#
# Phân biệt chính bằng SỐ TIẾNG và ĐỘ DÀI, không phải hướng cao độ: tai người
# đếm tiếng rất tốt nhưng nghe hướng cao độ rất kém khi ồn và ở xa. Bản cũ dựa
# hẳn vào hướng (660->880 với 880->660) và một nốt đơn cao/thấp, nên cả bốn
# nghe như nhau — "tít tít không biết đâu mà lần".
#
#   F1 (chế độ nghe) = 3 nốt   -> luôn nhiều tiếng nhất
#        bật rảnh tay : đi LÊN  do-mi-sol
#        về bấm giữ   : đi XUỐNG sol-mi-do
#   F2 (nguồn mic)   = 1 hoặc 2 tiếng
#        mic đeo      : 2 tiếng NGẮN, cao
#        mic thân robot: 1 tiếng DÀI, trầm
#
# Nghe được số tiếng là đã biết bấm trúng nút nào (3 = F1, 1-2 = F2), khỏi phải
# phân biệt cao độ; hướng cao độ chỉ còn là lớp xác nhận thứ hai.
_CUE_AMPLITUDE = 3600

# Loa nhỏ hụt bass và tai người nghe tần số thấp nhỏ hơn ở cùng mức: bù biên độ
# cho nốt trầm, không thì tiếng "mic thân robot" chìm mất giữa phòng ồn.
_LOW_TONE_BOOST = 1.4


def _tone_sequence_pcm(
    notes: tuple[tuple[float, float, float], ...],
    *,
    sample_rate: int,
    gap_s: float,
) -> bytes:
    """PCM s16le mono cho một chuỗi nốt (tần số Hz, độ dài giây, hệ số biên độ)."""
    fade_s = 0.006
    samples = array("h")
    for note_index, (frequency, duration_s, amplitude_scale) in enumerate(notes):
        tone_samples = max(1, int(sample_rate * duration_s))
        fade_samples = max(1, int(sample_rate * fade_s))
        peak = min(32000, int(_CUE_AMPLITUDE * amplitude_scale))
        for index in range(tone_samples):
            fade = min(1.0, index / fade_samples, (tone_samples - 1 - index) / fade_samples)
            amplitude = int(peak * max(0.0, fade))
            samples.append(
                int(amplitude * math.sin(2.0 * math.pi * frequency * index / sample_rate))
            )
        if note_index < len(notes) - 1:
            samples.extend([0] * max(1, int(sample_rate * gap_s)))
    if sys.byteorder != "little":
        samples.byteswap()
    return samples.tobytes()


def mode_cue_pcm(enabled: bool, *, sample_rate: int = 16000) -> bytes:
    """Cue BA nốt cho F1 — nhiều tiếng nhất nên không lẫn với F2.

    Đi lên = robot tự nghe (rảnh tay); đi xuống = chỉ mở mic khi giữ Select.
    Ba nốt chứ không phải hai: qua ba nốt thì hướng lên/xuống nghe rõ hẳn, còn
    hai nốt cách nhau một quãng ba thì ở xa gần như không phân biệt được.
    """
    triad = (523.25, 659.25, 783.99)  # do-mi-sol, nằm gọn trong dải loa nhỏ
    if not enabled:
        triad = tuple(reversed(triad))
    return _tone_sequence_pcm(
        tuple((frequency, 0.085, 1.0) for frequency in triad),
        sample_rate=sample_rate,
        gap_s=0.025,
    )


def mic_source_cue_pcm(external: bool, *, sample_rate: int = 16000) -> bytes:
    """Cue cho F2 — 2 tiếng ngắn cao (mic đeo) hoặc 1 tiếng dài trầm (mic thân).

    Số tiếng và độ dài là thứ tách nó khỏi cue ba nốt của F1; ai nghe cũng phân
    biệt được "hai tiếng cộc lốc" với "một tiếng kéo dài" mà không cần luyện tai.
    """
    if external:
        notes = ((1318.51, 0.06, 1.0), (1318.51, 0.06, 1.0))
        gap_s = 0.05
    else:
        notes = ((392.00, 0.30, _LOW_TONE_BOOST),)
        gap_s = 0.0
    return _tone_sequence_pcm(notes, sample_rate=sample_rate, gap_s=gap_s)


# Fraction of full scale where the output limiter starts bending (only used when gain > 1).
LIMITER_KNEE = 0.7

# PCM is written to the bridge only this far ahead of the estimated play position. The rest waits here, where
# hold() can pause it without losing a sample and stop_now() can drop it.
# A larger lead is safer against gaps when this process is busy, but a held answer stays audible for that long.
LEAD_S = 0.25
WRITE_S = 0.1
HOLD_LIMIT_S = 3.0  # a hold that nobody ends must not leave the robot silent
STOP_ACK_S = 0.5
DRY_LOG_S = 0.06  # heard as a break; the pauses of the voice itself are in the sound and do not count
# The first sound waits until so much of it is here, but not longer than START_WAIT_S. On 2026-12-24 the OpenAI reader sent 0.4 s
# of a sentence and then nothing for 0.6 s: a hole of 240 ms in the first word.
START_S = 0.8
START_WAIT_S = 0.35
# The controller takes the speaker for 4.3 s when the battery is low. Then the answer goes on from the last short pause in it.
BACK_S = 1.5
PAUSE_S = 0.08
RESUME_LIMIT_S = 8.0  # what is older than this fits nothing any more
STOPPED_MESSAGE = "r1_bridge speaker stopped"


def _after_pause(pcm: bytes, rate: int) -> int:
    """Where to begin again: the byte behind the last pause of PAUSE_S in this sound, or its end if there is none."""
    step = rate // 100
    samples = np.abs(np.frombuffer(pcm, np.int16).astype(np.int32))
    count = len(samples) // step
    if not count:
        return len(pcm)
    peaks = samples[len(samples) - count * step:].reshape(count, step).max(1)
    quiet = peaks < max(200, 0.03 * peaks.max())
    need = round(PAUSE_S * 100)
    for end in range(count, need - 1, -1):
        if quiet[end - need:end].all():
            return len(pcm) - (count - end) * step * 2
    return len(pcm)


class UnitreeSpeakerBridge(FrameProcessor):
    """Mirror output audio frames to `unitree_bridge/r1_bridge speaker`.

    The bridge expects raw PCM s16le, 16 kHz, mono on stdin. Frames continue
    downstream unchanged for the headless transport lifecycle.
    """

    def __init__(
        self,
        *,
        bridge_path: str | Path,
        network_interface: str,
        response_volume_percent: int,
        response_gain: float,
        app_name: str = "pipecat",
        sample_rate: int = 16000,
        audio_debug: bool = False,
        gate: AudioGate | None = None,
        speaking_marker_path: str | Path = "/run/hb/voice_speaking",
        playback_tail_s: float = 0.6,
        latency_tracker=None,
    ):
        super().__init__()
        self._bridge_path = Path(bridge_path)
        self._network_interface = network_interface
        self._app_name = app_name
        self._sample_rate = sample_rate
        self._response_volume_percent = response_volume_percent
        self._response_gain = response_gain
        self._limiter_table: array | None = None
        self._audio_debug = audio_debug
        self._gate = gate
        self._speaking_marker_path = Path(speaking_marker_path)
        self._marker_warning_logged = False
        self._process: asyncio.subprocess.Process | None = None
        self._stderr_task: asyncio.Task | None = None
        self._resampler = create_stream_resampler(quality="QQ")
        # Ngắt lượt KHÔNG rút lại được luồng ElevenLabs đang bay: lệnh huỷ tới OpenAI
        # thường rơi vào lúc nó đã trả lời xong ("Cancellation failed: no active
        # response found"), nên audio của lượt cũ vẫn đổ về sau khi lượt mới đã bắt
        # đầu. Hai luồng ghi chung một ống loa = nghe như robot đổi giọng giữa câu.
        # Chốt cờ này lúc bị ngắt và chỉ nhả ở TTSStartedFrame kế tiếp (mốc mở đầu
        # của lượt MỚI), để đuôi lượt cũ bị vứt thay vì phát đè.
        self._drop_until_next_tts = False
        # Double-click F1 ended hands-free: no word is heard until the person holds Select or turns hands-free on again. Only the cues
        # still sound. A remote that is lost ends hands-free too, but nobody asked for silence then.
        self._muted = False
        # A high-level action may temporarily own the speaker.  Keep the TTS
        # frames in a bounded turn-local queue instead of killing the bridge or
        # dropping the response.  A real interruption (double-tap Select) clears
        # this queue explicitly.
        self._deferred_audio: deque[OutputAudioRawFrame] = deque()
        self._deferred_audio_bytes = 0
        self._deferred_audio_limit_bytes = 4 * 1024 * 1024
        # Hai nguồn cùng gọi _write_audio (pipeline TTS và cue F1/F2) mà chung một
        # stream resampler có trạng thái + chung một stdin: không tuần tự hoá thì các
        # mẩu PCM xen kẽ nhau, đúng thứ tạo ra cảm giác "lật giọng".
        self._write_lock = asyncio.Lock()
        self._debug_last_log_at = time.monotonic()
        self._debug_speaker_bytes = 0
        self._debug_speaker_frames = 0
        self._voice_idle_task: asyncio.Task | None = None
        self._playback_deadline = 0.0
        self._queue = bytearray()  # PCM of the bridge format that was not written yet
        self._pump_task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._held_until, self._was_held = 0.0, False
        self._whole = True  # nothing more of this answer is to come from the TTS, so the start need not wait for it
        self._queued_at: float | None = None  # when the first sound of the queue came
        self._history = bytearray()  # the last BACK_S of what was written
        self._taken_at: float | None = None  # the controller has the speaker since then
        self._written = 0  # bytes since the start, without what stop_now() cut off
        self._answer_from = 0  # value of _written where the current answer starts
        self._stopping: asyncio.subprocess.Process | None = None
        self._stopped = asyncio.Event()
        self._on_played = None
        self._marker_refresh_s = 0.25
        # Grace period after the queued PCM should have finished playing.  It
        # covers what this process cannot observe: the DDS hop to PC1, the
        # speaker's own jitter buffer, and room reverb.  Too short and the mic
        # reopens while the robot is still audible, which in hands-free mode
        # lets the robot answer itself.
        self._playback_tail_s = playback_tail_s
        self._latency_tracker = latency_tracker
        self._bot_speaking = False
        if self._gate:
            self._gate.add_callback(self._on_gate_change)

    async def _on_gate_change(self, old: GateSnapshot, new: GateSnapshot):
        if new.ptt or new.conv_mode:
            self._muted = False
        elif old.conv_mode and new.remote_alive:
            logger.info("Hands-free was switched off: the robot is silent until Select is held or F1 is double-clicked")
            self._muted = self._whole = True
            await self.stop_now()
        if new.interrupt and not old.interrupt:
            # Double Select is an unconditional emergency stop for the voice
            # channel.  Killing the local speaker bridge flushes PCM that was
            # already queued, which a Realtime response cancellation alone
            # cannot retract.
            self._clear_deferred_audio()
            await self._preempt_process()
        elif old.speaker_allowed and not new.speaker_allowed:
            self._step_back()
        elif not old.speaker_allowed and new.speaker_allowed:
            taken_at, self._taken_at = self._taken_at, None
            if taken_at is not None and time.monotonic() - taken_at > RESUME_LIMIT_S:
                logger.info("The speaker was taken for {:.1f}s: the rest of the answer is dropped", time.monotonic() - taken_at)
                self._clear_deferred_audio()
                self._drop_queue()
                self._drop_until_next_tts = self._muted or not self._whole
            self._start_pump()
            await self._flush_deferred_audio()

    def _step_back(self) -> None:
        """Somebody else has the speaker now: what was written and not heard, and the words back to the last pause, are said again."""
        self._taken_at = time.monotonic()
        unplayed = self._unplayed_bytes()
        if not (unplayed or self._queue):
            return
        heard = len(self._history) - unplayed
        back = len(self._history) - _after_pause(bytes(self._history[:max(0, heard)]), self._sample_rate)
        back = min(back, self._written - self._answer_from, len(self._history)) & ~1
        if back > 0:
            self._queue[:0] = self._history[-back:]
            del self._history[-back:]
            self._written -= back
        self._playback_deadline = time.monotonic()
        logger.info("The answer goes on {:.2f}s before the place where it was stopped", max(0, back - unplayed) / 2 / self._sample_rate)

    def _clear_deferred_audio(self) -> None:
        self._deferred_audio.clear()
        self._deferred_audio_bytes = 0

    def _defer_audio(self, frame: OutputAudioRawFrame) -> None:
        frame_bytes = len(frame.audio)
        if frame_bytes > self._deferred_audio_limit_bytes:
            logger.warning("Dropping oversized deferred TTS frame while speaker is busy")
            return
        while (
            self._deferred_audio
            and self._deferred_audio_bytes + frame_bytes > self._deferred_audio_limit_bytes
        ):
            dropped = self._deferred_audio.popleft()
            self._deferred_audio_bytes -= len(dropped.audio)
        self._deferred_audio.append(frame)
        self._deferred_audio_bytes += frame_bytes

    async def _flush_deferred_audio(self) -> None:
        if not self._deferred_audio:
            return
        async with self._write_lock:
            while self._deferred_audio and self._gate and self._gate.snapshot.speaker_allowed:
                frame = self._deferred_audio.popleft()
                self._deferred_audio_bytes -= len(frame.audio)
                await self._write_audio_locked(frame)
            if not self._deferred_audio:
                self._deferred_audio_bytes = 0

    async def set_loudness(self, volume_percent: int, gain: float) -> None:
        """Another loudness while nobody speaks. The bridge takes the volume when it starts, so it is started again; a sentence that comes
        meanwhile waits for it, at most HOLD_LIMIT_S."""
        if gain != self._response_gain:
            self._response_gain, self._limiter_table = gain, None
        if volume_percent == self._response_volume_percent:
            return
        self._response_volume_percent = volume_percent
        process = self._process
        if process is None or process.returncode is not None:
            return  # the next start takes it
        await self.hold()
        try:
            await self._finish_process(process, graceful=True)
            await self._ensure_process()
        finally:
            self._was_held = False
            await self.resume()

    # ------------------------------------------------------------ interrupting the answer
    def set_played_callback(self, callback) -> None:
        """callback(pcm16k, at): PCM that was just written, and the estimated time.monotonic() at which it starts."""
        self._on_played = callback

    async def hold(self) -> None:
        """Pause the answer. What the bridge already has (at most LEAD_S) is still played; nothing is lost."""
        self._held_until, self._was_held = time.monotonic() + HOLD_LIMIT_S, True

    async def resume(self) -> None:
        self._held_until = 0.0
        self._wake.set()

    async def stop_now(self) -> None:
        """Silence the speaker and forget the rest of the answer, also what is still to come from the TTS."""
        self._drop_until_next_tts = True
        self._clear_deferred_audio()
        self._held_until = 0.0
        self._written -= self._unplayed_bytes()
        self._playback_deadline = time.monotonic()
        self._drop_queue()
        process = self._process
        if process and process.returncode is None:
            self._stopped.clear()
            self._stopping = process
            try:
                process.send_signal(signal.SIGUSR1)
            except ProcessLookupError:
                self._stopping = None
        if self._voice_idle_task:
            await self.cancel_task(self._voice_idle_task)
            self._voice_idle_task = None
        await self._mark_bot_stopped()
        if self._gate:
            await self._gate.set_voice_speaking(False)

    def heard_s(self) -> float:
        """Seconds of the current answer that were played, by the clock of this process.

        The way to the speaker and its buffer are not visible here, so the true value is a little lower.
        """
        return max(0, self._written - self._unplayed_bytes() - self._answer_from) / (self._sample_rate * 2)

    def left_s(self) -> float:
        """Seconds of speech that are here and not played yet; 0 when nothing is heard."""
        return max(0.0, self._playback_deadline - time.monotonic()) + len(self._queue) / (self._sample_rate * 2)

    def _unplayed_bytes(self) -> int:
        return int(max(0.0, self._playback_deadline - time.monotonic()) * self._sample_rate) * 2

    def _drop_queue(self) -> None:
        self._queue.clear()
        self._history.clear()
        self._queued_at = None
        self._answer_from = min(self._answer_from, self._written)

    def _start_pump(self) -> None:
        self._wake.set()
        if self._queue and not self._pump_task:
            self._pump_task = self.create_task(self._pump())

    async def _wait(self, seconds: float) -> None:
        self._wake.clear()
        try:
            await asyncio.wait_for(self._wake.wait(), seconds)
        except asyncio.TimeoutError:
            pass

    async def _pump(self) -> None:
        size = int(self._sample_rate * WRITE_S) * 2
        try:
            while self._queue:
                if self._gate and not self._gate.snapshot.speaker_allowed:
                    return  # started again when the speaker is free
                now = time.monotonic()
                lead = self._playback_deadline - now
                if lead <= 0 and (wait_s := self._start_wait_s(now)) > 0:
                    await self._wait(wait_s)
                elif now < self._held_until:
                    await self._wait(self._held_until - now)
                elif lead > LEAD_S - WRITE_S:
                    await asyncio.sleep(lead - (LEAD_S - WRITE_S))
                elif len(self._queue) < size and lead > WRITE_S:
                    await self._wait(lead - WRITE_S)  # more of this sentence may be on its way
                else:
                    await self._write_to_bridge(size)
        finally:
            self._pump_task = None

    def _start_wait_s(self, now: float) -> float:
        """Nothing plays now: how much longer to collect sound, so that the next words come without a hole."""
        if self._whole or self._queued_at is None or len(self._queue) >= START_S * self._sample_rate * 2:
            return 0.0
        return self._queued_at + START_WAIT_S - now

    async def _write_to_bridge(self, size: int) -> None:
        if self._stopping:
            # The bridge empties its pipe when it stops, so nothing new may be in there before it is done.
            stopping = self._stopping
            try:
                await asyncio.wait_for(self._stopped.wait(), STOP_ACK_S)
            except asyncio.TimeoutError:
                logger.warning("Speaker bridge did not confirm the stop; starting it again")
                await self._finish_process(stopping, graceful=False)
            self._stopping = None
        process = await self._ensure_process()
        if not process or not process.stdin:
            if not self._gate or self._gate.snapshot.speaker_allowed:
                self._drop_queue()
            return  # otherwise it goes on when the speaker is free
        # Nothing awaits between here and the end of the bookkeeping, so a stop never sees half of it.
        audio = bytes(self._queue[:size])
        if not audio or self._stopping or time.monotonic() < self._held_until or self._gate and not self._gate.snapshot.speaker_allowed:
            return
        del self._queue[:size]
        self._queued_at = time.monotonic() if self._queue else None
        self._history += audio
        del self._history[:-int(self._sample_rate * (BACK_S + LEAD_S)) * 2]
        starts_at = max(time.monotonic(), self._playback_deadline)
        dry_s = starts_at - self._playback_deadline
        if self._bot_speaking and dry_s >= DRY_LOG_S:
            logger.info("Speech had a gap of {:.0f} ms: {}", dry_s * 1000,
                        "it was held for a sound" if self._was_held else "the next sound came late")
        self._was_held = False
        self._written += len(audio)
        self._extend_playback_deadline(len(audio))
        try:
            process.stdin.write(audio)
            if self._on_played:
                self._on_played(audio, starts_at)
            await self._mark_voice_speaking(0)
            await process.stdin.drain()
            self._track_audio(len(audio))
        except (BrokenPipeError, ConnectionResetError) as error:
            logger.warning(f"Unitree speaker bridge pipe closed: {error}")
            await self._finish_process(process, graceful=False)

    def _extend_playback_deadline(self, audio_bytes: int):
        """Estimate when PCM already handed to the bridge will finish playing.

        ElevenLabs can produce audio faster than the robot speaker consumes it.
        Consequently, TTSStoppedFrame means "generation ended", not "the robot
        speaker is silent".  Keep the marker alive for the queued PCM duration.
        """
        now = time.monotonic()
        audio_s = max(0, audio_bytes) / float(self._sample_rate * 2)
        self._playback_deadline = max(now, self._playback_deadline) + audio_s

    async def _mark_voice_speaking(self, audio_bytes: int):
        self._extend_playback_deadline(audio_bytes)
        self._touch_speaking_marker()
        if not self._voice_idle_task:
            # Claim the slot before the awaits below: two writers interleaving
            # there would each spawn an idle task, and the loser would clear
            # voice_speaking out from under the winner.
            self._voice_idle_task = self.create_task(self._clear_voice_after_idle())
        if not self._bot_speaking:
            self._bot_speaking = True
            if self._latency_tracker:
                self._latency_tracker.mark("turn_to_first_audio_ms")
            await self.broadcast_frame(BotStartedSpeakingFrame)
        if self._gate:
            await self._gate.set_voice_speaking(True)

    def set_playback_tail_s(self, seconds: float) -> None:
        """Update echo protection when the operator changes the live mic."""
        self._playback_tail_s = seconds

    async def _clear_voice_after_idle(self):
        # Refresh mtime while the speaker bridge drains queued PCM.  run_r1
        # deliberately rejects a stale marker, so merely leaving the file in
        # place is insufficient for responses longer than gesture_voice_stale_s.
        try:
            while True:
                remaining = self._remaining_s()
                if remaining > 0:
                    await asyncio.sleep(min(self._marker_refresh_s, remaining))
                    if self._remaining_s() > 0:
                        self._touch_speaking_marker()
                    continue

                if self._gate:
                    await self._gate.set_voice_speaking(False)
                await self._mark_bot_stopped()
                # Releasing the flag takes several awaits, and _mark_voice_speaking
                # only spawns a replacement for this task when the slot is empty -
                # which it is not until the `finally` below.  Audio that landed in
                # that window extended the deadline synchronously, so re-check it:
                # returning now would latch voice_speaking with nobody left to
                # clear it and the microphone would never reopen.
                if self._remaining_s() <= 0:
                    return
        finally:
            self._voice_idle_task = None

    def _remaining_s(self) -> float:
        """How long the answer still occupies the speaker, echo tail included."""
        if self._pump_task and self._queue:
            return self._marker_refresh_s  # not written yet, or on hold
        return self._playback_deadline + self._playback_tail_s - time.monotonic()

    async def _mark_bot_stopped(self):
        self._clear_speaking_marker()
        if not self._bot_speaking:
            return
        self._bot_speaking = False
        await self.broadcast_frame(BotStoppedSpeakingFrame)

    def _touch_speaking_marker(self):
        try:
            self._speaking_marker_path.parent.mkdir(parents=True, exist_ok=True)
            self._speaking_marker_path.touch(exist_ok=True)
            self._marker_warning_logged = False
        except OSError as error:
            if not self._marker_warning_logged:
                logger.warning(
                    f"Cannot update voice speaking marker "
                    f"{self._speaking_marker_path}: {error}"
                )
                self._marker_warning_logged = True

    def _clear_speaking_marker(self):
        try:
            self._speaking_marker_path.unlink(missing_ok=True)
            self._marker_warning_logged = False
        except OSError as error:
            if not self._marker_warning_logged:
                logger.warning(
                    f"Cannot clear voice speaking marker "
                    f"{self._speaking_marker_path}: {error}"
                )
                self._marker_warning_logged = True

    def _track_audio(self, audio_bytes: int):
        if not self._audio_debug:
            return

        self._debug_speaker_bytes += audio_bytes
        self._debug_speaker_frames += 1

        now = time.monotonic()
        if now - self._debug_last_log_at < 1.0:
            return

        audio_ms = self._debug_speaker_bytes / (self._sample_rate * 2) * 1000
        logger.info(
            "Audio output debug: "
            f"robot_speaker={self._debug_speaker_bytes} bytes/"
            f"{self._debug_speaker_frames} frames/~{audio_ms:.0f}ms"
        )
        self._debug_last_log_at = now
        self._debug_speaker_bytes = 0
        self._debug_speaker_frames = 0

    async def _read_stderr(self, process: asyncio.subprocess.Process):
        while process.returncode is None and process.stderr:
            line = await process.stderr.readline()
            if not line:
                return
            message = line.decode(errors="replace").strip()
            if message.startswith("r1_bridge speaker ready:"):
                logger.info(f"Unitree speaker bridge: {message}")
            elif message.startswith(STOPPED_MESSAGE):
                if process is self._stopping:
                    self._stopped.set()
            else:
                logger.warning(f"Unitree speaker bridge stderr: {message}")

    async def _ensure_process(self) -> asyncio.subprocess.Process | None:
        if self._gate and not self._gate.snapshot.speaker_allowed:
            return None
        if self._process and self._process.returncode is None:
            return self._process

        if not self._bridge_path.exists():
            logger.warning(f"Unitree speaker bridge is not built: {self._bridge_path}")
            return None

        env = os.environ.copy()
        self._process = await asyncio.create_subprocess_exec(
            str(self._bridge_path),
            "speaker",
            self._network_interface,
            self._app_name,
            str(self._response_volume_percent),
            stdin=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        logger.info(
            f"Started Unitree speaker bridge on {self._network_interface}: "
            f"{self._bridge_path} (response_volume={self._response_volume_percent}%, "
            f"response_gain={self._response_gain})"
        )
        self._stderr_task = self.create_task(self._read_stderr(self._process))
        return self._process

    async def _write_audio(
        self, frame: OutputAudioRawFrame, *, defer_if_blocked: bool = True
    ):
        if self._gate:
            snapshot = self._gate.snapshot
            if not snapshot.speaker_allowed or snapshot.interrupt:
                if snapshot.interrupt:
                    return
                if defer_if_blocked:
                    self._defer_audio(frame)
                return
        # Giữ khoá quanh CẢ resample lẫn ghi: resampler là bộ lọc có trạng thái nên
        # hai lời gọi đan nhau vừa làm hỏng trạng thái lọc vừa trộn PCM trong ống.
        async with self._write_lock:
            await self._write_audio_locked(frame)

    async def _write_audio_locked(self, frame: OutputAudioRawFrame):
        audio = frame.audio
        if frame.num_channels == 2:
            stereo = array("h")
            stereo.frombytes(audio)
            if sys.byteorder != "little":
                stereo.byteswap()
            mono = array(
                "h",
                ((stereo[i] + stereo[i + 1]) // 2 for i in range(0, len(stereo) - 1, 2)),
            )
            if sys.byteorder != "little":
                mono.byteswap()
            audio = mono.tobytes()
        elif frame.num_channels != 1:
            logger.warning(f"Unsupported channel count for Unitree speaker: {frame.num_channels}")
            return

        audio = await self._resampler.resample(audio, frame.sample_rate, self._sample_rate)
        if audio and not self._queue:
            self._queued_at = time.monotonic()
        self._queue += self._apply_gain(audio)
        self._start_pump()

    async def play_mode_cue(self, enabled: bool) -> bool:
        """Play the local conversation on/off cue if voice owns the speaker."""
        if self._gate and not self._gate.snapshot.speaker_allowed:
            logger.info("Skipping conversation mode cue: speaker is preempted")
            return False
        await self._write_audio(
            OutputAudioRawFrame(
                audio=mode_cue_pcm(enabled, sample_rate=self._sample_rate),
                sample_rate=self._sample_rate,
                num_channels=1,
            ),
            defer_if_blocked=False,
        )
        return True

    async def play_mic_source_cue(self, external: bool) -> bool:
        """Confirm an F2 press out loud if voice owns the speaker."""
        if self._gate and not self._gate.snapshot.speaker_allowed:
            logger.info("Skipping microphone source cue: speaker is preempted")
            return False
        await self._write_audio(
            OutputAudioRawFrame(
                audio=mic_source_cue_pcm(external, sample_rate=self._sample_rate),
                sample_rate=self._sample_rate,
                num_channels=1,
            ),
            defer_if_blocked=False,
        )
        return True

    def _gain_table(self) -> array:
        """int16 -> int16 lookup for gain > 1: linear up to the knee, then a smooth limiter.

        Below LIMITER_KNEE the sample is exactly ``sample * gain``; above it the curve bends
        towards full scale (slope 1 at the knee), so loud peaks never wrap or hard-clip.
        """
        if self._limiter_table is None:
            knee = LIMITER_KNEE * 32767.0
            room = 32767.0 - knee

            def limit(sample: int) -> int:
                level = abs(sample) * self._response_gain
                if level > knee:
                    level = knee + room * math.tanh((level - knee) / room)
                return int(math.copysign(level, sample))

            # Indexed by the unsigned 16-bit view of the sample.
            self._limiter_table = array(
                "h", (limit(i if i < 32768 else i - 65536) for i in range(65536))
            )
        return self._limiter_table

    def _apply_gain(self, audio: bytes) -> bytes:
        if self._response_gain == 1.0 or not audio:
            return audio
        samples = array("h")
        samples.frombytes(audio)
        if sys.byteorder != "little":
            samples.byteswap()
        if self._response_gain > 1.0:
            table = self._gain_table()
            samples = array("h", (table[sample & 0xFFFF] for sample in samples))
        else:
            for index, sample in enumerate(samples):
                samples[index] = int(sample * self._response_gain)
        if sys.byteorder != "little":
            samples.byteswap()
        return samples.tobytes()

    async def _stop_pump(self) -> None:
        self._written -= self._unplayed_bytes()
        self._playback_deadline = time.monotonic()
        self._drop_queue()
        if self._pump_task:
            await self.cancel_task(self._pump_task)
            self._pump_task = None
        self._stopping = None
        self._held_until = 0.0

    async def _preempt_process(self):
        await self._stop_pump()
        if self._voice_idle_task:
            await self.cancel_task(self._voice_idle_task)
            self._voice_idle_task = None
        process = self._process
        self._process = None
        if process:
            await self._finish_process(process, graceful=False)
        await self._mark_bot_stopped()
        if self._gate:
            await self._gate.set_voice_speaking(False)

    async def _finish_process(self, process: asyncio.subprocess.Process, *, graceful: bool) -> None:
        if self._stderr_task:
            await self.cancel_task(self._stderr_task)
            self._stderr_task = None
        if self._process is process:
            self._process = None
        if graceful and process.stdin:
            process.stdin.close()
            try:
                await process.stdin.wait_closed()
            except Exception:
                pass
        if process.returncode is None and not graceful:
            process.terminate()
        if process.returncode is None:
            try:
                await asyncio.wait_for(process.wait(), timeout=2.0 if graceful else 1.0)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()

    async def _stop_process(self):
        await self._stop_pump()
        if self._voice_idle_task:
            await self.cancel_task(self._voice_idle_task)
            self._voice_idle_task = None
        process = self._process
        if process:
            await self._finish_process(process, graceful=True)
        if self._gate:
            await self._gate.set_voice_speaking(False)
        await self._mark_bot_stopped()

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if isinstance(frame, InterruptionFrame):
            # Vứt mọi audio còn bay tới từ lượt vừa bị huỷ, tới khi lượt MỚI mở màn.
            # _preempt_process() (đường double-tap Select) chỉ xả được PCM ĐÃ xếp
            # hàng; nó không chặn được frame đến muộn — những frame đó sẽ được ghi
            # thẳng vào tiến trình bridge mới và phát đè lên câu trả lời mới.
            self._drop_until_next_tts = self._whole = True
            self._clear_deferred_audio()
            if not self._muted:  # then only the cue of F1 can be in there
                self._drop_queue()
            # Trạng thái bộ lọc thuộc về luồng vừa bị bỏ; mang sang lượt sau là méo.
            # Tráo dưới khoá: cue F1/F2 có thể đang resample ngay lúc này.
            async with self._write_lock:
                self._resampler = create_stream_resampler(quality="QQ")
        elif isinstance(frame, TTSStartedFrame):
            self._drop_until_next_tts = self._whole = self._muted  # words of a muted answer stay unheard, also when Select is held in its middle
            if self._gate and not self._gate.snapshot.speaker_allowed:
                self._drop_queue()
            # A new response supersedes any old response that was waiting for
            # the high-level speaker reservation to end.
            self._clear_deferred_audio()
        elif isinstance(frame, LLMFullResponseStartFrame):
            # One response can have several of these. While its audio is still playing the count goes on.
            if self._drop_until_next_tts or not (self._queue or self._unplayed_bytes()):
                self._answer_from = self._written

        if direction is FrameDirection.DOWNSTREAM and isinstance(frame, OutputAudioRawFrame):
            if not self._drop_until_next_tts:
                await self._write_audio(frame)
        elif direction is FrameDirection.DOWNSTREAM and isinstance(frame, TTSStoppedFrame):
            # Generation can finish while the speaker bridge still has seconds
            # of queued PCM.  _clear_voice_after_idle sends BotStopped only once
            # the estimated playback deadline has elapsed.
            self._whole = True
            self._wake.set()
        elif isinstance(frame, (CancelFrame, EndFrame)):
            await self._stop_process()

        await self.push_frame(frame, direction)
