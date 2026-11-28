"""Command line: `sre-stl lint <pack>`, `sre-stl snapshot <pack>`."""

import argparse
import json
import sys

from sre_stl.contract.lint import lint
from sre_stl.contract.load import load_contract


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="sre-stl")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_lint = sub.add_parser("lint", help="check a contract pack is complete")
    p_lint.add_argument("pack")
    p_snap = sub.add_parser("snapshot", help="build a live snapshot and print signals and premise states")
    p_snap.add_argument("pack")
    args = ap.parse_args(argv)

    loaded = load_contract(args.pack)
    if args.cmd == "lint":
        findings = lint(loaded)
        for f in findings:
            print(f"  {f}")
        status = "FAIL" if findings else "OK"
        print(f"{status}: {loaded.contract.pack} v{loaded.contract.version} (hash {loaded.hash}), "
              f"{len(loaded.contract.requirements)} requirements, {len(loaded.contract.premises)} premises, "
              f"{len(findings)} findings")
        return 1 if findings else 0

    if args.cmd == "snapshot":
        from sre_stl.signals.snapshot import build_snapshot

        snap = build_snapshot(loaded)
        print(json.dumps(snap.summary(), indent=2, default=str))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
