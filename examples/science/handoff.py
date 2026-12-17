"""Copy a complete, idle evidence store for review, excluding caches and launch logs."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from praxic_evidence.handoff import export


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("conclusion")
    parser.add_argument("destination", type=Path)
    parser.add_argument("--snapshot", required=True, help="Record inventory from the source study")
    args = parser.parse_args()
    print(
        json.dumps(
            export(args.source, args.conclusion, args.destination, snapshot=args.snapshot),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
