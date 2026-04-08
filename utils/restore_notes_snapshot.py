#!/usr/bin/env python3
"""Restore a notes snapshot exported under backups/notes_backup_*/.

By default, this script runs in dry-run mode and prints what it would restore.
Use --apply to actually write notes via `notes load <key> <file>`.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Dict, List


def find_latest_snapshot(backups_dir: Path) -> Path:
    snapshots = sorted(p for p in backups_dir.iterdir() if p.is_dir() and p.name.startswith("notes_backup_"))
    if not snapshots:
        raise FileNotFoundError(f"No notes_backup_* directories found in {backups_dir}")
    return snapshots[-1]


def load_manifest(snapshot_dir: Path) -> Dict:
    manifest_path = snapshot_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Manifest not found: {manifest_path}")
    with manifest_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if "keys" not in data or not isinstance(data["keys"], list):
        raise ValueError(f"Invalid manifest format: {manifest_path}")
    return data


def restore_entry(snapshot_dir: Path, key: str, rel_file: str, apply: bool) -> None:
    src_file = snapshot_dir / rel_file
    if not src_file.exists():
        raise FileNotFoundError(f"Snapshot file missing: {src_file}")

    if not apply:
        shown_key = key if key else "<ROOT>"
        print(f"DRY-RUN: notes load {shown_key} {rel_file}")
        return

    # Empty string key is the root document in this notes store.
    subprocess.run(["notes", "load", key, str(src_file)], check=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Restore notes snapshot from backups directory")
    parser.add_argument(
        "--snapshot-dir",
        help="Path to a notes_backup_* directory (default: latest in ./backups)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually restore notes; default is dry-run",
    )
    parser.add_argument(
        "--start-index",
        type=int,
        default=0,
        help="Resume restore from this manifest index (default: 0)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Maximum number of entries to process (default: all)",
    )
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[1]
    backups_dir = repo_root / "backups"

    try:
        snapshot_dir = Path(args.snapshot_dir).resolve() if args.snapshot_dir else find_latest_snapshot(backups_dir)
        manifest = load_manifest(snapshot_dir)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    entries: List[Dict] = manifest["keys"]
    if args.start_index < 0 or args.start_index >= len(entries):
        print(f"ERROR: --start-index {args.start_index} out of range for {len(entries)} entries", file=sys.stderr)
        return 1

    selected = entries[args.start_index :]
    if args.limit > 0:
        selected = selected[: args.limit]

    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"Mode: {mode}")
    print(f"Snapshot: {snapshot_dir}")
    print(f"Entries selected: {len(selected)} (from total {len(entries)})")

    restored = 0
    for idx, entry in enumerate(selected, start=args.start_index):
        key = entry.get("key", "")
        rel_file = entry.get("file", "")
        if not rel_file:
            print(f"ERROR: Invalid manifest entry at index {idx}: missing file", file=sys.stderr)
            return 1
        try:
            restore_entry(snapshot_dir, key, rel_file, args.apply)
            restored += 1
        except subprocess.CalledProcessError as exc:
            print(f"ERROR: notes load failed at index {idx} (key={key!r}): {exc}", file=sys.stderr)
            return 1
        except Exception as exc:
            print(f"ERROR: restore failed at index {idx} (key={key!r}): {exc}", file=sys.stderr)
            return 1

    print(f"Done. Processed {restored} entries.")
    if not args.apply:
        print("No changes were made. Re-run with --apply to restore.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
