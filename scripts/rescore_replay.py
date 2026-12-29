"""Offline deterministic re-scorer and ATIF v2.0 exporter for replay bundles.

Usage:
    python scripts/rescore_replay.py --bundle path/to/replay_bundle.json --strict
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from rle.scoring.rescore import rescore_bundle
from rle.tracking.replay import load_replay_bundle, save_atif_v2


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--bundle", type=Path, required=True, help="Path to replay_bundle.json")
    ap.add_argument(
        "--weights-json",
        type=Path,
        default=None,
        help="Optional JSON file overriding scoring weights",
    )
    ap.add_argument("--out-json", type=Path, default=None, help="Write rescore report JSON here")
    ap.add_argument("--atif-out", type=Path, default=None, help="Write ATIF v2.0 trajectory JSON")
    ap.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero when any tick differs from recorded composite score",
    )
    args = ap.parse_args()

    t0 = time.monotonic()
    bundle = load_replay_bundle(args.bundle, verify=True)
    weights = None
    if args.weights_json is not None:
        weights = json.loads(args.weights_json.read_text(encoding="utf-8"))
    report = rescore_bundle(bundle, weights=weights, verify_hashes=False)
    elapsed_ms = (time.monotonic() - t0) * 1000

    if args.out_json is not None:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    if args.atif_out is not None:
        save_atif_v2(bundle, args.atif_out)

    print(
        f"rescored {report.tick_count} ticks | "
        f"exact_match={report.exact_match} | "
        f"max_abs_delta={report.max_abs_delta} | "
        f"final={report.final_rescored_composite} | "
        f"elapsed={elapsed_ms:.1f}ms",
    )
    if args.strict and not report.exact_match:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
