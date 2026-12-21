"""V04/V06: do both chunking settings send the same words to the TTS provider? Text only, no sound, no network.

  python clause_text.py REPLIES.json     L06 cloud.json: every spoken reply, through the product's TTS service

The app's own TTS factory runs in a real pipecat pipeline. Only the provider socket is replaced, by one that records what
it is sent and answers with silence. Each setting reads all replies in one session, so state left by a reply would show.
"""
import asyncio
import json
from pathlib import Path
import statistics
import sys

import live_voice as lv
from pipecat.frames.frames import BotStoppedSpeakingFrame, InterruptionFrame

INTERRUPT = object()  # in place of a token: the user cuts in here
OFFLINE = {"ELEVENLABS_API_KEY": "offline-unused", "ELEVENLABS_VOICE_ID": "offline-unused"}


def tokens(text, size):
    return [text[i:i + size] for i in range(0, len(text), size)]


async def _send(cfg, replies, timeout_s):
    rc = lv.RunContext(cfg, lv.Caps(1, 1.0, 10**9), silent_tts=True)
    sent = []
    rec = lv.Recorder()
    tts = lv.make_tts(rc, cfg, rec)
    record = tts._send_text

    async def spy(text, context_id):
        if text.strip():
            sent[-1].append(text.strip())
        await record(text, context_id)

    tts._send_text = spy
    async with lv.running([tts, lv.Probe(rec, "sink")], rec, {"elevenlabs": tts}) as worker:
        assert await lv.wait_ready(rc, lambda: tts._websocket is not None), "no session"
        for pieces in replies:
            sent.append([])
            rec.done.clear()
            await worker.queue_frame(lv.LLMFullResponseStartFrame())
            for piece in pieces:
                if piece is INTERRUPT:
                    assert await worker.flush_pipeline(timeout=timeout_s)
                    await worker.queue_frame(InterruptionFrame())
                    break
                await worker.queue_frame(lv.LLMTextFrame(piece))
            else:
                await worker.queue_frame(lv.LLMFullResponseEndFrame())
                await asyncio.wait_for(rec.done.wait(), timeout_s)
                await worker.queue_frame(BotStoppedSpeakingFrame())  # the speaker's signal; TTS pauses until it comes
            assert not rec.errors, rec.errors
            assert await worker.flush_pipeline(timeout=timeout_s)
    return sent


def send(variant, replies, timeout_s=5.0):
    """What the provider is sent for each reply (a list of token lists). variant None keeps the checked-in setting."""
    cfg = lv.build_config(OFFLINE, None)
    return asyncio.run(_send(cfg if variant is None else lv.replace(cfg, elevenlabs_first_chunk=variant), replies, timeout_s))


def words(pieces):
    return " ".join(pieces).split()


def compare(texts, sentence, clause):
    """Pairs of the same reply. A word cut in two ("3," + "5") or lost makes the word lists differ."""
    differ = {name: [i for i, t in enumerate(texts) if words(sent[i]) != t.split()] for name, sent in (("sentence", sentence), ("clause", clause))}
    lost = {name: [i for i, t in enumerate(texts) if "".join(words(sent[i])) != "".join(t.split())]
            for name, sent in (("sentence", sentence), ("clause", clause))}
    first = [(len(s[0].split()), len(c[0].split())) for s, c in zip(sentence, clause) if s and c]
    return {"replies": len(texts),
            "letters_lost_or_added": lost, "words_differ_from_reply": differ,
            "starts_earlier": sum(c < s for s, c in first), "starts_later": sum(c > s for s, c in first),
            "words_before_first_send_median": {"sentence": statistics.median(s for s, _ in first),
                                               "clause": statistics.median(c for _, c in first)},
            "shortest_first_piece_words": {"sentence": min(s for s, _ in first), "clause": min(c for _, c in first)}}


def main():
    lv.logger.remove()
    rows = json.loads(Path(sys.argv[1]).read_text())["rows"]
    texts = [r["said"].strip() for r in rows if r["said"].strip() and not r["error"]]
    replies = [tokens(t, 4) for t in texts]
    base, clause, back = send("sentence", replies), send("clause", replies), send("sentence", replies)
    out = compare(texts, base, clause)
    out["back_to_sentence_is_identical"] = back == base
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
