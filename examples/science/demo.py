"""Exercise the scientific graph against five rows from a workflow."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from praxic_evidence.poisson import poisson_trial


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("manifest", type=Path, nargs="?", help="External measurements")
    source.add_argument("--table", help="Recorded five-mesh table ID in the project")
    parser.add_argument("--toolchain", type=Path, required=True)
    parser.add_argument("--limit-ppb", type=int, default=1_000_000)
    args = parser.parse_args()
    report = poisson_trial(
        args.project,
        args.manifest,
        table=args.table,
        toolchain=args.toolchain,
        limit_ppb=args.limit_ppb,
    )
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
