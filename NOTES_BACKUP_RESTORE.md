# Notes Backup and Restore Runbook

This repository includes a full notes snapshot and a restore utility.

## Snapshot

Frozen snapshot directory:

- `backups/notes_backup_20260408_205650/`
- `backups/notes_backup_20260408_205650/manifest.json`
- `backups/notes_backup_20260408_205650/docs/*.json`

## Restore Utility

Script:

- `utils/restore_notes_snapshot.py`

Default behavior is dry-run. Use `--apply` to write data.

### Preview restore (no writes)

```bash
python3 utils/restore_notes_snapshot.py \
  --snapshot-dir backups/notes_backup_20260408_205650
```

### Full restore (active notes server)

```bash
python3 utils/restore_notes_snapshot.py \
  --snapshot-dir backups/notes_backup_20260408_205650 \
  --apply
```

### Restore against another instance

```bash
NOTES_URL=http://127.0.0.1:8020 \
python3 utils/restore_notes_snapshot.py \
  --snapshot-dir backups/notes_backup_20260408_205650 \
  --apply
```

### Resume partial restore

```bash
python3 utils/restore_notes_snapshot.py \
  --snapshot-dir backups/notes_backup_20260408_205650 \
  --apply \
  --start-index 120
```

### Continue-on-error mode

```bash
python3 utils/restore_notes_snapshot.py \
  --snapshot-dir backups/notes_backup_20260408_205650 \
  --apply \
  --continue-on-error
```

Optional custom error report path:

```bash
python3 utils/restore_notes_snapshot.py \
  --snapshot-dir backups/notes_backup_20260408_205650 \
  --apply \
  --continue-on-error \
  --error-report tmp/restore_errors.json
```

## Validation Status

- Isolated restore test was run against a separate gdata-server instance (`127.0.0.1:8020`).
- Snapshot now restores `340/340` entries successfully.

## Notes

- Root note key is represented by `docs/ROOT.json` in the snapshot.
- `manifest.json` is authoritative for key-to-file mapping during restore.
