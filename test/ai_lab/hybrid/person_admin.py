"""Admin CLI tool for managing local KB002 V4 person identity profiles (lab / offline).

Supports:
  import    Import a JSON manifest of fake/authorized entries (idempotent by admin_id).
  list      Show non-biometric metadata only (person_id, name, source, status, version, templates count).
  update    Update display_name / call_name.
  disable   Disable a profile immediately (excluded from matching).
  delete    Permanently delete profile + templates (requires --confirm).

SECURITY:
- NEVER stores raw images inside the runtime store.
- NEVER prints embedding vectors or match scores.
- Do NOT commit real profiles, real names, or biometric vectors to Git.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hybrid.person_identity import FaceSample, PersonStore  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="KB002 V4 Person Identity Admin Tool")
    parser.add_argument("--store", required=True, help="Path to local profile store JSON")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_imp = sub.add_parser("import", help="Import profiles from manifest JSON")
    p_imp.add_argument("--manifest", required=True, help="Path to manifest JSON")

    sub.add_parser("list", help="List profiles (metadata only, no vectors)")

    p_upd = sub.add_parser("update", help="Update display/call name")
    p_upd.add_argument("--id", required=True)
    p_upd.add_argument("--name")
    p_upd.add_argument("--call-name")

    p_dis = sub.add_parser("disable", help="Disable profile")
    p_dis.add_argument("--id", required=True)

    p_del = sub.add_parser("delete", help="Permanently delete profile")
    p_del.add_argument("--id", required=True)
    p_del.add_argument("--confirm", action="store_true", help="Confirm verified deletion")

    args = parser.parse_args(argv)
    store = PersonStore(args.store)

    if args.cmd == "import":
        entries = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
        results = []
        for entry in entries:
            samples = [
                FaceSample(
                    faces=s.get("faces", 1),
                    quality=s.get("quality", 0.9),
                    vector=s.get("vector"),
                    encoder_version=s.get("encoder_version", store.encoder_version),
                )
                for s in entry.get("samples", [])
            ]
            res = store.import_admin(
                admin_id=entry["admin_id"],
                display_name=entry["display_name"],
                call_name=entry.get("call_name"),
                samples=samples,
                extra=entry.get("extra"),
            )
            results.append({"admin_id": entry["admin_id"], **res})
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "list":
        rows = [
            {
                "person_id": p.person_id,
                "display_name": p.display_name,
                "call_name": p.call_name,
                "source": p.source,
                "status": p.status,
                "version": p.version,
                "template_count": len(p.templates),
            }
            for p in store.profiles.values()
        ]
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "update":
        print(json.dumps(store.update_profile(args.id, display_name=args.name, call_name=args.call_name), ensure_ascii=False))
        return 0

    if args.cmd == "disable":
        print(json.dumps(store.disable_profile(args.id), ensure_ascii=False))
        return 0

    if args.cmd == "delete":
        print(json.dumps(store.delete_profile(args.id, verified=args.confirm), ensure_ascii=False))
        return 0 if args.confirm else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
