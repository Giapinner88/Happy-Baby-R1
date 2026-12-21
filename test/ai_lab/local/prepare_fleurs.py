"""Cut a fixed, seeded subset of the FLEURS vi_vn test split (google/fleurs, CC-BY-4.0).

    python prepare_fleurs.py ~/workspace/hb-assets/datasets/fleurs-vi/<revision>

The folder already holds test.tsv and test.tar.gz. One recording per sentence, written as mono PCM16.
Adults reading Wikipedia sentences: this says nothing about children's speech.
"""
import argparse
import csv
import json
from pathlib import Path
import random
import struct
import tarfile
import wave

import numpy as np

from adapter import file_sha256

SEED, COUNT = 20261221, 100


def read_wav(data):
    """FLEURS files are RIFF with PCM16 or float32 samples. Return (rate, int16 samples)."""
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("not a WAV file")
    at, fmt = 12, None
    while at + 8 <= len(data):
        tag, size = data[at:at + 4], struct.unpack_from("<I", data, at + 4)[0]
        body = data[at + 8:at + 8 + size]
        if tag == b"fmt ":
            fmt = struct.unpack_from("<HHIIHH", body)
        elif tag == b"data":
            code, channels, rate, _, _, bits = fmt
            if channels != 1 or (code, bits) not in ((1, 16), (3, 32)):
                raise ValueError("unexpected WAV format: %s" % (fmt,))
            if code == 1:
                return rate, np.frombuffer(body, "<i2")
            return rate, np.clip(np.frombuffer(body, "<f4") * 32768, -32768, 32767).astype("<i2")
        at += 8 + size + size % 2
    raise ValueError("no data chunk")


def write_pcm16(path, rate, pcm):
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1), wav.setsampwidth(2), wav.setframerate(rate)
        wav.writeframes(pcm.tobytes())


def pick(rows, seed=SEED, count=COUNT):
    """Seeded choice of distinct sentences, then of one recording for each."""
    groups = {}
    for row in rows:
        groups.setdefault(row[0], []).append(row)
    rng = random.Random(seed)
    return [rng.choice(sorted(groups[key])) for key in rng.sample(sorted(groups), count)]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path)
    folder = parser.parse_args().folder
    with open(folder / "test.tsv", encoding="utf-8", newline="") as handle:
        chosen = pick(list(csv.reader(handle, delimiter="\t", quoting=csv.QUOTE_NONE)))
    wanted, items = {row[1]: row for row in chosen}, {}
    out = folder / "subset"
    out.mkdir(exist_ok=True)
    with tarfile.open(folder / "test.tar.gz") as archive:
        for member in archive:
            name = Path(member.name).name
            if not member.isfile() or name not in wanted:
                continue
            rate, pcm = read_wav(archive.extractfile(member).read())
            write_pcm16(out / name, rate, pcm)
            row = wanted[name]
            items[name] = {"file": "subset/" + name, "sentence_id": row[0], "text": row[2], "gender": row[-1],
                           "seconds": round(len(pcm) / rate, 3), "sha256": file_sha256(out / name)}
    if len(items) != COUNT:
        raise SystemExit("found %d of %d recordings" % (len(items), COUNT))
    manifest = {"repo": "google/fleurs", "revision": folder.name, "split": "vi_vn/test", "license": "cc-by-4.0",
                "seed": SEED, "archive_sha256": file_sha256(folder / "test.tar.gz"),
                "tsv_sha256": file_sha256(folder / "test.tsv"),
                "limits": "Adult read speech. Not children's speech.", "items": [items[r[1]] for r in chosen]}
    path = folder / "subset.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(len(items), "files", round(sum(i["seconds"] for i in items.values()), 1), "s", file_sha256(path))


if __name__ == "__main__":
    main()
