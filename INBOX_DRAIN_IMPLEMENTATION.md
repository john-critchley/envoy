# Inbox Drain Implementation Status

This document summarizes what is currently implemented for inbox-drain behavior in Envoy.

## Implemented

- Inbox scan phase added as a first-class non-terminal phase:
  - Runtime starts new work in `inbox_scan`.
  - Schema/default phase registry includes `inbox_scan`.
  - Notes-backed phase docs were added (`envoy/states/inbox_scan`) and state index updated.
- Header-level drain scan and grouping:
  - Unread headers are scanned first.
  - Items are grouped by normalized subject to process related threads together.
  - Group order is deterministic (oldest message first, then by group size).
- Drain session note writing:
  - Each scan writes a note under `envoy/drain/<timestamp>`.
  - Note records group and message metadata for traceability.
- IMAP custom flag support:
  - `imap_client.py` now supports setting and clearing arbitrary flags.
  - Orchestrator uses `$EnvoyAnalysed` to mark messages scanned by Envoy.
- Processing by scanned IMAP IDs:
  - Full messages are fetched by the IDs returned from scan, avoiding races with post-flag searches.
- Idempotency guard:
  - If a reply already exists in `Sent` for the same `In-Reply-To`, the message is skipped and moved to `Done`.
- Continuation flow compatibility:
  - Continuation payload state is restored for retries/resume.
  - Continuation marker emails are cleaned up (moved to `Done`) after processing.
- Safety for mixed phase sources:
  - Required runtime phase `inbox_scan` is force-included even if older note registries are missing it.

## Recent Refactor

- Per-email setup logic was extracted into helper functions in `orchestrator.py`:
  - `_skip_if_already_replied`
  - `_prepare_email_processing_state`
  - `_cleanup_continuation_email`
- Main loop behavior is unchanged; complexity is reduced by moving setup/guard/cleanup concerns out of `main()`.

## Verified

- Syntax check passed for `orchestrator.py`, `imap_client.py`, and `envoy_schema.py`.
- `test_inbox_drain.py` passes.
- Prior session live checks confirmed drain grouping and `inbox_scan` note consumption in runtime logs.

## Remaining Work

- Optional deeper refactor: extract the inner iteration/action body into a dedicated per-email execution helper.
- Add broader regression coverage for continuation edge cases under mixed folder states.
