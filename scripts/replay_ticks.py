"""Replay a run into a directory served by serve_dashboard.py.

Supports both:
- Keyframe + Delta replay bundles (Issue #86) via ``--bundle <path>``
  (also auto-detected at ``<spread-dir>/<model>/replay_bundle.json``).
- Legacy snapshot directories (``<spread-dir>/<model>/tick_snapshots/snap_*.json``).

Usage:
  python scripts/replay_ticks.py --model fable5 [--interval 2.0] [--loop]
  python scripts/replay_ticks.py --bundle replay_bundle.json --seek 10 --interval 0
"""
from __future__ import annotations

import argparse
import json
import shutil
import time
from pathlib import Path

from rle.tracking.replay import (
    ReplayBundle,
    iter_reconstructed_ticks,
    load_replay_bundle,
    save_atif_v2,
    seek_state,
)


def snap_sort_key(p: Path) -> int:
    try:
        return int(json.loads(p.read_text(encoding="utf-8")).get("tick", 0))
    except (json.JSONDecodeError, OSError):
        return 0


def _bundle_tick_payload(bundle: ReplayBundle, rec: object, state_dict: dict[str, object]) -> dict:
    from rle.tracking.replay import DeltaRecord, KeyframeRecord

    assert isinstance(rec, (KeyframeRecord, DeltaRecord))
    return {
        "tick": rec.game_tick,
        "tick_index": rec.tick_index,
        "day": rec.day,
        "macro_time": rec.macro_time,
        "harness": rec.harness or bundle.metadata.harness,
        "record_type": rec.record_type,
        "state_hash": rec.state_hash,
        "execution": {
            "executed": rec.executed,
            "failed": rec.failed,
            "total": rec.total,
        },
        "score": (
            {"composite": rec.score_composite, "metrics": rec.score_metrics}
            if rec.score_composite is not None
            else None
        ),
        "score_delta": rec.score_delta,
        "colony": state_dict.get("colony"),
    }


def _replay_bundle(
    bundle_path: Path,
    target: Path,
    *,
    interval: float,
    loop: bool,
    seek: int | None,
    export_atif: Path | None,
) -> None:
    bundle = load_replay_bundle(bundle_path, verify=True)
    if export_atif is not None:
        save_atif_v2(bundle, export_atif)
        print(f"exported ATIF v2.0 trajectory -> {export_atif}")

    if seek is not None:
        state = seek_state(bundle, seek)
        rec = next(r for r in bundle.records if r.tick_index == seek)
        payload = _bundle_tick_payload(bundle, rec, state.model_dump(mode="json"))
        target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"seeked tick_index={seek} (game_tick={rec.game_tick}) -> {target}")
        return

    print(
        f"replaying bundle {bundle_path} ({len(bundle.records)} ticks, "
        f"K={bundle.metadata.keyframe_interval}) -> {target} "
        f"@ {interval}s/tick{' (loop)' if loop else ''}",
    )
    while True:
        for rec, state in iter_reconstructed_ticks(bundle):
            payload = _bundle_tick_payload(bundle, rec, state.model_dump(mode="json"))
            target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            print(f"  tick_index={rec.tick_index} game_tick={rec.game_tick} ({rec.record_type})")
            if interval > 0:
                time.sleep(interval)
        if not loop:
            break


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", default=None, help="model dir name under --spread-dir")
    ap.add_argument("--bundle", type=Path, default=None, help="path to replay_bundle.json")
    ap.add_argument("--seek", type=int, default=None, help="seek to a single tick_index (bundle)")
    ap.add_argument(
        "--export-atif", type=Path, default=None, help="export ATIF v2.0 trajectory JSON (bundle)",
    )
    ap.add_argument("--spread-dir", default=r"c:\Users\redmo\Projects\RLE\results\spread")
    ap.add_argument("--replay-dir", default=r"c:\Users\redmo\Projects\RLE\results\replay")
    ap.add_argument("--interval", type=float, default=2.0, help="seconds per tick")
    ap.add_argument("--loop", action="store_true", help="repeat forever")
    args = ap.parse_args()

    out = Path(args.replay_dir)
    out.mkdir(parents=True, exist_ok=True)
    target = out / "latest_tick.json"

    bundle_path: Path | None = args.bundle
    if bundle_path is None and args.model:
        candidate = Path(args.spread_dir) / args.model / "replay_bundle.json"
        if candidate.is_file():
            bundle_path = candidate

    if bundle_path is not None:
        _replay_bundle(
            bundle_path,
            target,
            interval=args.interval,
            loop=args.loop,
            seek=args.seek,
            export_atif=args.export_atif,
        )
        return

    if not args.model:
        raise SystemExit("Pass either --bundle or --model")

    snaps_dir = Path(args.spread_dir) / args.model / "tick_snapshots"
    snaps = sorted(snaps_dir.glob("snap_*.json"), key=snap_sort_key)
    if not snaps:
        raise SystemExit(f"no snapshots in {snaps_dir}")

    print(f"replaying {len(snaps)} ticks of {args.model} -> {target} "
          f"@ {args.interval}s/tick{' (loop)' if args.loop else ''}")
    while True:
        for s in snaps:
            shutil.copyfile(s, target)
            tick = json.loads(s.read_text(encoding="utf-8")).get("tick")
            print(f"  tick {tick}")
            if args.interval > 0:
                time.sleep(args.interval)
        if not args.loop:
            break


if __name__ == "__main__":
    main()
