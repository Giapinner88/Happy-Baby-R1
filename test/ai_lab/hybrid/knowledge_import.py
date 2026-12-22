"""Turn a CSV of facts into a draft event (KB002A). A person reads the draft and approves it by hand.

    python knowledge_import.py facts.csv --event ID --name "..." --starts 2030-06-01T09:00:00+07:00 \
        --ends 2030-06-02T18:00:00+07:00 --out draft.json

UTF-8, with or without BOM. Columns: key, topic, questions, text, source and optionally ends, tool. Several example
questions in one cell are separated by "|". Every bad row is reported, nothing is overwritten and nothing is approved.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hybrid.knowledge import KnowledgeError, check_event, check_fact  # noqa: E402

COLUMNS, OPTIONAL = ("key", "topic", "questions", "text", "source"), ("ends", "tool")
FORMULA = tuple("=+-@＝＋－＠")  # a spreadsheet would run a cell that starts like this when the file is opened again


def _refused(cell):
    if any(unicodedata.category(c) in ("Cc", "Cf") for c in cell):
        return "control characters are not allowed"
    if cell.lstrip().startswith(FORMULA):
        return "starts like a spreadsheet formula"
    return None


def read_facts(path):
    """(facts, errors). Each error starts with the line on which its row begins."""
    facts, errors, keys = [], [], set()
    with open(path, encoding="utf-8-sig", newline="") as stream:
        # Python 3.10 stops at a NUL without saying where, so it goes on as another control character
        reader = csv.reader((text.replace("\0", "\1") for text in stream), strict=True)
        header = next(reader, [])
        for name in COLUMNS:
            if name not in header:
                errors.append("line 1: missing column %s" % name)
        for name in header:
            if name not in COLUMNS + OPTIONAL or header.count(name) > 1:
                errors.append("line 1: unknown or repeated column %r" % name)
        if errors:
            return facts, errors
        while True:
            line = reader.line_num + 1
            try:
                row = next(reader, None)
            except csv.Error as error:  # a broken quote: what follows cannot be told apart
                errors.append("line %d: %s, the rest of the file was not read" % (line, error))
                break
            if row is None:
                break
            if not any(cell.strip() for cell in row):
                continue  # spreadsheets leave empty rows at the end
            if len(row) != len(header):
                errors.append("line %d: has %d cells, the header has %d" % (line, len(row), len(header)))
                continue
            bad = ["line %d: %s: %s" % (line, name, _refused(cell)) for name, cell in zip(header, row) if _refused(cell)]
            if bad:
                errors.extend(bad)
                continue
            fact = {name: cell.strip() for name, cell in zip(header, row) if cell.strip() or name in COLUMNS}
            fact["questions"] = [q.strip() for q in fact["questions"].split("|") if q.strip()]
            try:
                check_fact(fact, "line %d: " % line)
            except KnowledgeError as error:
                errors.append(str(error))
                continue
            if fact["key"] in keys:
                errors.append("line %d: key: %r is used twice" % (line, fact["key"]))
                continue
            keys.add(fact["key"])
            facts.append(fact)
    if not facts and not errors:
        errors.append("line 2: no facts")
    return facts, errors


def main(argv=None):
    parser = argparse.ArgumentParser(description="CSV of facts to a draft event")
    parser.add_argument("csv")
    for name in ("event", "name", "starts", "ends", "out"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args(argv)
    try:
        facts, errors = read_facts(args.csv)
        if not errors:
            event = {"id": args.event, "version": 1, "status": "draft", "name": args.name, "aliases": [],
                     "starts": args.starts, "ends": args.ends, "facts": facts}
            check_event(event, "")
            text = json.dumps(event, ensure_ascii=False, indent=2) + "\n"
            with open(args.out, "x", encoding="utf-8", newline="\n") as stream:
                stream.write(text)
    except FileExistsError:
        errors = ["%s: already exists, choose another name" % args.out]
    except UnicodeDecodeError:
        errors = ["%s: not UTF-8, save it as CSV UTF-8" % args.csv]
    except (OSError, csv.Error, KnowledgeError) as error:
        errors = [str(error)]
    for error in errors:
        print(error, file=sys.stderr)
    if errors:
        return 1
    print("%s: %d facts, status draft" % (args.out, len(facts)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
