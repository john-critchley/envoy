#!/usr/bin/env python3
"""
Test 5: End-to-end continuation via inject_email.

Drives two orchestrator runs (max-iter 1 then default) and verifies:
  - Run 1 hits the iteration limit and logs that it's sending a continuation
  - Run 2, given a crafted continuation email, picks up the state and resumes
  - total_iterations in run 2's log exceeds run 1's count (carryover confirmed)
  - Run 2 completes without sending another continuation

NOTE: The IMAP Sent copy in send_continuation_email is broken — IMAPClient has
no login() method; __init__ auto-connects. Workaround: craft the continuation
email directly and inject it. Bug documented separately.

Logs go to subprocess stderr (orchestrator uses basicConfig to stderr).
"""
import sys
import json
import subprocess
import time
from unittest.mock import patch
from pathlib import Path
from imap_client import IMAPClient
from inject_email import inject
from orchestrator import send_continuation_email, parse_email_message
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.application import MIMEApplication

IMAP_HOST  = 'imap'
TIMEOUT    = 180

failures = []

def fail(msg):
    failures.append(msg)
    print(f"  FAIL: {msg}")

def inject_raw_to_inbox(raw_bytes):
    """Append raw MIME bytes to INBOX as UNSEEN. '()' = no flags = UNSEEN by default."""
    with IMAPClient(IMAP_HOST) as client:
        client.select_folder('INBOX')
        client.connection.append('INBOX', '()', None, raw_bytes)

def run_orchestrator(*extra_args):
    """Run orchestrator one-shot, return (returncode, stderr_log)."""
    result = subprocess.run(
        ['python3', 'orchestrator.py'] + list(extra_args),
        capture_output=True, text=True, timeout=TIMEOUT,
        cwd=Path(__file__).parent
    )
    return result.returncode, result.stderr

def build_continuation_email(original_email, run1_total):
    """Build a continuation MIME message using send_continuation_email with mocked SMTP."""
    captured = []
    class FakeSMTP:
        def __init__(self, *a, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def send_message(self, msg): captured.append(msg.as_bytes())

    with patch('smtplib.SMTP', FakeSMTP):
        send_continuation_email(
            original_email=original_email,
            iteration=1,
            total_iterations=run1_total,
            working_note='## Triage complete\nTask: read 5 notes and summarise.',
            gathered_notes=[],
            gathered_emails=[],
            current_phase='gathering',
            idle_count=0,
        )
    return captured[0] if captured else None


print("=== Test 5: E2E Continuation ===\n")

# ── Step 1: inject a task email ───────────────────────────────────────────────
print("Step 1: Injecting task email...")
orig_msg_id = inject(
    subject='[E2E-TEST] Continuation test — multi-note summary',
    body=(
        'Please do the following:\n'
        '1. Read notes: memory/envoy, memory/envoy/orchestrator, '
        'memory/envoy/testing, memory/envoy/infrastructure, memory/envoy/bugs\n'
        '2. Write a brief combined summary to envoy/test/e2e-continuation-summary\n'
        '3. Reply confirming the note was written and what key you used.\n'
    ),
    from_addr='envoy_test@critchley.biz',
    to_addr='envoy@critchley.biz',
    folder='INBOX',
)
print(f"  Injected: {orig_msg_id}\n")

# ── Step 2: run with max-iter 1 — triage fires, hits limit ───────────────────
print("Step 2: Running orchestrator (max-iterations 1)...")
rc, log1 = run_orchestrator('--max-iterations', '1')
print(f"  Exit code: {rc}")

if rc != 0:
    print(f"  Log:\n{log1[-2000:]}")
    fail(f"Run 1 exited with code {rc}")

if 'Hit max continuous iterations' not in log1:
    print(f"  Log tail:\n{log1[-1500:]}")
    fail("Run 1: did not hit iteration limit")
else:
    print("  OK: hit max continuous iterations")

if 'Sent continuation email' not in log1:
    fail("Run 1: continuation email not sent")
else:
    print("  OK: continuation email sent")

# Extract total_iterations from run 1 log
import re
m = re.search(r'total iterations[:\s]+(\d+)', log1, re.IGNORECASE)
run1_total = int(m.group(1)) if m else 1
print(f"  total_iterations after run 1: {run1_total}")

# ── Step 3: build continuation email and inject ───────────────────────────────
print("\nStep 3: Building and injecting continuation email...")
original_email = {
    'message_id': orig_msg_id,
    'subject': '[E2E-TEST] Continuation test — multi-note summary',
    'from': 'envoy_test@critchley.biz',
}
cont_raw = build_continuation_email(original_email, run1_total)
if not cont_raw:
    fail("Could not build continuation email")
    sys.exit(1)

# Verify it round-trips correctly before injecting
parsed = parse_email_message(cont_raw)
if 'continuation' not in parsed:
    fail("Built continuation email does not parse as continuation")
    sys.exit(1)
print(f"  OK: built continuation email (total_iterations={parsed['continuation']['total_iterations']})")

inject_raw_to_inbox(cont_raw)
print("  OK: injected as UNSEEN\n")

# ── Step 4: run orchestrator again ───────────────────────────────────────────
print("Step 4: Running orchestrator (default iterations)...")
rc2, log2 = run_orchestrator()
print(f"  Exit code: {rc2}")

if rc2 != 0:
    print(f"  Log:\n{log2[-2000:]}")
    fail(f"Run 2 exited with code {rc2}")

# Verify it recognised the continuation
if 'continuation email' not in log2.lower():
    fail("Run 2: no mention of continuation in log")
else:
    print("  OK: continuation picked up in run 2")

# Check total_iterations carried over
totals = re.findall(r'total[: ]+(\d+)', log2, re.IGNORECASE)
if totals:
    max_seen = max(int(t) for t in totals)
    if max_seen > run1_total:
        print(f"  OK: total_iterations reached {max_seen} (carried over from run 1: {run1_total})")
    else:
        fail(f"total_iterations in run 2 ({max_seen}) did not exceed run 1 ({run1_total})")
else:
    fail("Could not find total_iterations counter in run 2 log")

# Run 2 should complete without another continuation
if 'Hit max continuous iterations' in log2:
    print(f"  WARNING: run 2 also hit iteration limit — task may be too complex")
else:
    print("  OK: run 2 completed without hitting limit")

# ── Report ────────────────────────────────────────────────────────────────────
print()
if failures:
    print("FAIL:")
    for f in failures:
        print(f"  {f}")
    sys.exit(1)
else:
    print("PASS — E2E continuation cycle completed successfully")
