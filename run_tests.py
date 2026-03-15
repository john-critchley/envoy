#!/usr/bin/env python3
"""
Envoy integration test suite.

Sends 6 test emails, moving to the next as soon as each completes.
Collects replies and log snippets from each run for later analysis.

Results saved to: ~/py/envoy/test_results/run_YYYYMMDD_HHMMSS/
  summary.json      — structured results for all tests
  test_N_reply.txt  — full reply body for each test
  test_N_log.txt    — relevant envoy.log lines for each test
"""

import sys, os, time, json, email, re
from datetime import datetime
from pathlib import Path
from email import policy as epolicy

sys.path.insert(0, str(Path(__file__).parent))
from imap_client import IMAPClient
from inject_email import inject

# ── Config ────────────────────────────────────────────────────────────────────
GAP_SECS       = 30        # pause after each test before injecting next
REPLY_TIMEOUT  = 10 * 60   # max wait for a reply
POLL_SECS      = 10        # polling interval
LOG_PATH       = Path(__file__).parent / 'envoy.log'
RESULTS_BASE   = Path(__file__).parent / 'test_results'
FROM_ADDR      = 'envoy_test@critchley.biz'
TO_ADDR        = 'envoy@critchley.biz'

# ── Test definitions ─────────────────────────────────────────────────────────
TESTS = [
    {
        "id": 1,
        "name": "direct-note-retrieval",
        "subject": "Test 1/6: Direct note retrieval",
        "body": (
            "Please look up the note envoy/todo and send me just the items "
            "listed under 'Essential (Do Next)' as a plain numbered list. "
            "No other commentary needed — just the list."
        ),
        "hypothesis": "Tests basic note lookup by direct key. Should succeed in 1-2 iterations.",
    },
    {
        "id": 2,
        "name": "plan-first-compliance",
        "subject": "Test 2/6: Multi-step task — plan-first rule",
        "body": (
            "Please do the following four things:\n"
            "1. Read the note envoy/architecture-summary\n"
            "2. Read the note envoy/design-phases-v2\n"
            "3. Write a brief comparison of the two documents to a new note "
            "at envoy/test/arch-comparison, noting any gaps or contradictions\n"
            "4. Send me a summary of what you wrote\n\n"
            "Please confirm in your reply whether you created a plan note "
            "before starting, and whether it was cleaned up at the end."
        ),
        "hypothesis": "Tests plan-first rule. Expect plan note envoy/task/.../plan created and deleted.",
    },
    {
        "id": 3,
        "name": "email-folder-search",
        "subject": "Test 3/6: Email search across a folder",
        "body": (
            "Please search the folder Projects/Z80-sudoku-challenge and tell me:\n"
            "- How many emails are in that folder?\n"
            "- List all their subjects\n"
            "- Which is the most recent, and what is its date?\n\n"
            "Use search_emails with the folder parameter."
        ),
        "hypothesis": "Tests multi-folder IMAP search. Should find 16 messages.",
    },
    {
        "id": 4,
        "name": "move-to-done-policy",
        "subject": "Test 4/6: Email disposition — move to Done",
        "body": (
            "Please look at the emails currently sitting in INBOX that are "
            "already marked as read (Seen) and move them all to Done. "
            "Report how many you moved and list their subjects.\n\n"
            "This is a test of your email retention policy — "
            "do NOT delete any emails."
        ),
        "hypothesis": "Tests move-to-Done policy. Several old read emails should be moved, not deleted.",
    },
    {
        "id": 5,
        "name": "scratch-cleanup",
        "subject": "Test 5/6: Research task with scratch cleanup",
        "body": (
            "Please read envoy/code-overview, envoy/orchestrator, and "
            "envoy/design-phases-v2. Write a concise note at "
            "envoy/test/system-overview that describes how envoy works "
            "end-to-end for someone new to the project (what it is, how it "
            "processes emails, and the phase model in brief).\n\n"
            "In your reply, explicitly state: (a) whether you created a plan "
            "note, (b) whether any scratch/ or tmp/ notes were created, and "
            "(c) whether they were cleaned up."
        ),
        "hypothesis": "Tests multi-note research, output to permanent note, and scratch cleanup.",
    },
    {
        "id": 6,
        "name": "self-knowledge",
        "subject": "Test 6/6: Self-knowledge — retention and organisation policy",
        "body": (
            "Please answer the following questions from memory and your notes:\n"
            "1. What is your current email retention/disposition policy? "
            "Where is it documented? Quote the key rule verbatim.\n"
            "2. What namespaces are you allowed to delete notes from autonomously "
            "during a maintenance run?\n"
            "3. What note key pattern do you use for task plan notes?"
        ),
        "hypothesis": "Tests whether policy updates from today are accessible and correctly stated.",
    },
]

# ── Helpers ───────────────────────────────────────────────────────────────────
def log(msg):
    ts = datetime.now().strftime('%H:%M:%S')
    print(f"[{ts}] {msg}", flush=True)


def get_log_size():
    return LOG_PATH.stat().st_size if LOG_PATH.exists() else 0


def get_log_lines_since(offset):
    """Return new lines added to envoy.log since byte offset."""
    if not LOG_PATH.exists():
        return []
    with open(LOG_PATH, 'rb') as f:
        f.seek(offset)
        return f.read().decode('utf-8', errors='replace').splitlines()


def wait_for_completion(message_id, log_offset, timeout):
    """
    Poll envoy.log until we see the injected message being processed.
    Returns (completed: bool, new_log_lines: list).
    """
    deadline = time.time() + timeout
    # Strip angle brackets for matching
    mid_bare = message_id.strip('<>')

    while time.time() < deadline:
        time.sleep(POLL_SECS)
        lines = get_log_lines_since(log_offset)
        # Look for our Message-ID appearing in the log (fetch or move)
        for line in lines:
            if mid_bare in line and ('Processing complete' in line or
                                     'Moved email' in line or
                                     'No emails found' in line):
                return True, lines
        # Also accept: "Processing complete" appearing after our injection time
        # (simpler heuristic — any completion after we started)
        complete_lines = [l for l in lines if 'Processing complete for email' in l]
        if complete_lines:
            return True, lines

    return False, get_log_lines_since(log_offset)


def fetch_latest_sent_reply(subject_fragment):
    """Fetch the most recent Sent email matching subject_fragment."""
    try:
        client = IMAPClient('imap')
        client.select_folder('Sent')
        status, data = client.connection.search(None, 'ALL')
        ids = data[0].split()
        # Search recent messages (last 10) for matching subject
        for msg_id in reversed(ids[-10:]):
            status, data = client.connection.fetch(msg_id, '(RFC822)')
            if status != 'OK':
                continue
            msg = email.message_from_bytes(data[0][1], policy=epolicy.default)
            subj = str(msg.get('subject', ''))
            if subject_fragment.lower() in subj.lower() or 'Re:' in subj:
                body = msg.get_body(preferencelist=('plain',))
                client.connection.logout()
                return {
                    'subject': subj,
                    'date': str(msg.get('date', '')),
                    'body': body.get_content() if body else '[no plain body]',
                }
        client.connection.logout()
    except Exception as e:
        return {'error': str(e)}
    return None


def find_sent_reply_for(message_id, log_lines):
    """Extract outbound Message-ID from log lines, then fetch that email."""
    # Look for the outbound Message-ID logged after our processing
    outbound_mid = None
    for line in log_lines:
        m = re.search(r'Outbound Message-ID: (<[^>]+>)', line)
        if m:
            outbound_mid = m.group(1)  # take the last one found

    if not outbound_mid:
        return None

    try:
        client = IMAPClient('imap')
        client.select_folder('Sent')
        status, data = client.connection.search(None, 'ALL')
        ids = data[0].split()
        bare = outbound_mid.strip('<>')
        for msg_id in reversed(ids[-15:]):
            status, data = client.connection.fetch(msg_id, '(RFC822)')
            if status != 'OK':
                continue
            msg = email.message_from_bytes(data[0][1], policy=epolicy.default)
            if bare in str(msg.get('message-id', '')):
                body = msg.get_body(preferencelist=('plain',))
                client.connection.logout()
                return {
                    'subject': str(msg.get('subject', '')),
                    'date': str(msg.get('date', '')),
                    'outbound_message_id': outbound_mid,
                    'body': body.get_content() if body else '[no plain body]',
                }
        client.connection.logout()
    except Exception as e:
        return {'error': str(e)}
    return None


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    run_ts = datetime.now().strftime('%Y%m%d_%H%M%S')
    results_dir = RESULTS_BASE / f'run_{run_ts}'
    results_dir.mkdir(parents=True, exist_ok=True)

    log(f"Envoy test suite starting — results in {results_dir}")
    log(f"6 tests, next starts {GAP_SECS}s after each completes")
    log("")

    all_results = []

    for i, test in enumerate(TESTS):
        test_start = time.time()
        log(f"{'='*60}")
        log(f"TEST {test['id']}/6: {test['name']}")
        log(f"Hypothesis: {test['hypothesis']}")

        # Capture log offset before injection
        log_offset = get_log_size()

        # Inject
        try:
            mid = inject(test['subject'], test['body'], FROM_ADDR, TO_ADDR, 'INBOX')
            log(f"Injected — Message-ID: {mid}")
        except Exception as e:
            log(f"INJECTION FAILED: {e}")
            all_results.append({**test, 'status': 'inject_failed', 'error': str(e)})
            continue

        # Wait for processing
        log(f"Waiting for envoy to process (up to {REPLY_TIMEOUT//60} min)...")
        completed, log_lines = wait_for_completion(mid, log_offset, REPLY_TIMEOUT)

        elapsed = int(time.time() - test_start)
        status = 'completed' if completed else 'timeout'
        log(f"Status: {status} ({elapsed}s)")

        # Collect reply
        reply = find_sent_reply_for(mid, log_lines)
        if reply:
            log(f"Reply found: {reply['subject']}")
        else:
            log("No reply found in Sent folder")

        # Save log snippet
        log_file = results_dir / f'test_{test["id"]}_log.txt'
        log_file.write_text('\n'.join(log_lines))

        # Save reply
        if reply and 'body' in reply:
            reply_file = results_dir / f'test_{test["id"]}_reply.txt'
            reply_file.write_text(
                f"Subject: {reply['subject']}\n"
                f"Date: {reply['date']}\n"
                f"{'='*60}\n"
                f"{reply['body']}"
            )

        result = {
            **test,
            'status': status,
            'elapsed_secs': elapsed,
            'injected_message_id': mid,
            'reply': reply,
            'log_lines_count': len(log_lines),
        }
        all_results.append(result)

        # Write running summary
        summary_path = results_dir / 'summary.json'
        summary_path.write_text(json.dumps(all_results, indent=2))

        # Short pause to let daemon re-enter IDLE before next injection
        if i < len(TESTS) - 1:
            log(f"Pausing {GAP_SECS}s before next test...")
            time.sleep(GAP_SECS)

    log("")
    log("="*60)
    log("ALL TESTS COMPLETE")
    log(f"Results: {results_dir}")
    log("")

    # Print summary table
    print(f"\n{'ID':<4} {'Name':<30} {'Status':<12} {'Elapsed':<10} {'Reply?'}")
    print('-' * 65)
    for r in all_results:
        has_reply = 'yes' if r.get('reply') and 'body' in r.get('reply', {}) else 'no'
        print(f"{r['id']:<4} {r['name']:<30} {r['status']:<12} {r.get('elapsed_secs', 0):<10} {has_reply}")


if __name__ == '__main__':
    main()
