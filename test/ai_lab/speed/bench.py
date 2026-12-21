#!/usr/bin/env python3
"""Speed lab benchmark runner.

    bench.py list
    bench.py <command> [--variant a,b] [--pairs N] [--seed N] [--out DIR] [command options]

A command is the file `bench_<command>.py` in this folder. This file is never edited to add one. The module has:
    DESCRIPTION: str                     shown by `list`
    VARIANTS: tuple[str, ...]            optional; the first is the default for --variant
    add_arguments(parser)                optional; its own options
    run(ctx) -> dict                     may be async. ctx has variants, pairs, seed, out (a Path), guard and the
                                         module's options. Return {"ok": bool, "table": [row dicts], ...}.
The runner blocks every non-loopback connection, writes <out>/<command>.json, prints the table and exits 0
when `ok` is true (or absent), 1 when false, 2 on bad usage, 3 when the module cannot be imported.
"""
import argparse
import asyncio
import importlib
import inspect
import json
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
LAB = HERE.parent
if __package__ in (None, ""):  # run as a script: make `speed` importable, keep this folder off the path
    sys.path[:] = [str(LAB)] + [p for p in sys.path if Path(p or ".").resolve() != HERE]
    __package__ = "speed"

from speed import fakes, metrics  # noqa: E402

NAME = re.compile(r"^[a-z][a-z0-9_]*$")


def discover(extra_dirs=()):
    """command -> file, from bench_<command>.py in this folder (and in extra_dirs, for tests)."""
    found = {}
    for folder in (HERE, *map(Path, extra_dirs)):
        for path in sorted(folder.glob("bench_*.py")):
            name = path.stem[len("bench_"):]
            if NAME.match(name):
                found.setdefault(name, path)
    return found


def load(name, path):
    if path.parent == HERE:
        return importlib.import_module("speed.bench_" + name)
    spec = importlib.util.spec_from_file_location("speed.bench_" + name, path, submodule_search_locations=None)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def main(argv=None, extra_dirs=()):
    argv = list(sys.argv[1:] if argv is None else argv)
    commands = discover(extra_dirs)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        print("commands: " + (", ".join(sorted(commands)) or "(none)"))
        return 0 if argv else 2
    command, rest = argv[0], argv[1:]
    if command == "list":
        for name, path in sorted(commands.items()):
            try:
                text = load(name, path).DESCRIPTION
            except Exception as error:  # a broken module must not hide the others
                text = "IMPORT FAILED: %r" % error
            print("%-12s %s" % (name, text))
        return 0
    if command not in commands:
        print("unknown command %r; known: %s" % (command, ", ".join(sorted(commands)) or "(none)"), file=sys.stderr)
        return 2
    try:
        module = load(command, commands[command])
    except Exception as error:
        print("cannot import bench_%s: %r" % (command, error), file=sys.stderr)
        return 3
    parser = argparse.ArgumentParser(prog="bench.py " + command, description=getattr(module, "DESCRIPTION", None))
    variants = tuple(getattr(module, "VARIANTS", ()))
    parser.add_argument("--variant", default=",".join(variants[:1]) or None, help="comma list; known: " + ",".join(variants))
    parser.add_argument("--pairs", type=int, default=30)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--out", type=Path, default=None)
    if hasattr(module, "add_arguments"):
        module.add_arguments(parser)
    ctx = parser.parse_args(rest)
    ctx.variants = [v for v in (ctx.variant or "").split(",") if v]
    unknown = [v for v in ctx.variants if variants and v not in variants]
    if unknown or ctx.pairs < 1:
        parser.error("unknown variant %s or pairs < 1" % unknown)
    ctx.out = Path(ctx.out or tempfile.mkdtemp(prefix="hb-speed-"))
    ctx.out.mkdir(parents=True, exist_ok=True)
    with fakes.loopback_only(ctx.out / "netguard") as guard:
        ctx.guard = guard
        result = module.run(ctx)
        if inspect.isawaitable(result):
            result = asyncio.run(result)
    report = {"command": command, "variants": ctx.variants, "pairs": ctx.pairs, "seed": ctx.seed, "result": result}
    (ctx.out / (command + ".json")).write_text(json.dumps(report, indent=1, ensure_ascii=False, default=str) + "\n")
    print(metrics.format_table(result.get("table") or []))
    print(json.dumps({k: v for k, v in result.items() if k != "table"}, ensure_ascii=False, default=str))
    return 0 if result.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
