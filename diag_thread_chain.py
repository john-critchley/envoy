#!/usr/bin/env python3
"""
Semantic diagnostic for the thread chain feature.

Injects a synthetic 3-email thread, runs fetch_thread_chain, renders exactly
what the LLM would receive as context, and optionally submits that to 'ask'
to verify the context is coherent.

Usage:
    python3 diag_thread_chain.py                 # use most recent INBOX unread
    python3 diag_thread_chain.py --inject        # inject test thread first, then run
    python3 diag_thread_chain.py --ask           # also send rendered context to ask
    python3 diag_thread_chain.py --inject --ask  # full end-to-end check
    python3 diag_thread_chain.py <message-id>    # test against a specific email

Named scenarios (--scenario <name>):
    baseline          3-email thread: A→B→C, all present (default with --inject)
    missing-ancestor  C references A+B, only B injected; A absent (tests not_available)
    first-message     Trigger has no In-Reply-To or References (single email, pool of 1)
    references-only   Trigger has References but no In-Reply-To
    broken-irt        In-Reply-To points to a MID not in References
    upgrade-sim       Show pool before and after a simulated add_emails upgrade of #3
    folder-restore    Verify client.current_folder is restored after fetch_thread_chain
    duplicate-mids    References contains the same MID twice (deduplication check)
"""

import argparse
import json
import os
import subprocess
import sys
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from imap_client import IMAPClient
from orchestrator import (
    EmailCache, fetch_thread_chain, parse_email_message, fetch_unread_emails,
    _HEADER_FIELDS, _MID_PATTERN,
)

IMAP_HOST = 'imap'
TEST_FROM = 'alice@example.com'
TEST_TO   = 'envoy@critchley.biz'
ASK_SCRIPT = '/home/john/py/ask/ask_with_files_structured.py'


# ── Thread injection ───────────────────────────────────────────────────────────

def inject_thread(client: IMAPClient) -> str:
    """
    Inject a 3-email thread: A (Done) → B (Done) → C (INBOX, trigger).
    Returns the Message-ID of C (the trigger).

    Thread storyline:
      A: Alice asks about a project status update.
      B: Envoy (bob@) replies with a partial answer, says will follow up.
      C: Alice replies asking for the follow-up — this is what triggers Envoy now.
    """
    ts = int(time.time())

    # Email A — oldest, in Done
    mid_a = f"<thread-diag-A-{ts}@critchley.biz>"
    msg_a = EmailMessage()
    msg_a['From']       = TEST_FROM
    msg_a['To']         = TEST_TO
    msg_a['Subject']    = 'Project Alpha — status update?'
    msg_a['Date']       = formatdate(timeval=time.time() - 7200, localtime=True)
    msg_a['Message-ID'] = mid_a
    msg_a.set_content(
        "Hi,\n\nCan you give me an update on Project Alpha? "
        "Specifically: are we still on track for the Q1 deadline, "
        "and has the budget been approved?\n\nThanks,\nAlice"
    )
    client.select_folder('Done')
    client.connection.append('Done', '()', None, msg_a.as_bytes())
    print(f"  Injected A → Done: {mid_a}")

    # Email B — middle, reply from envoy, also in Done
    mid_b = f"<thread-diag-B-{ts}@critchley.biz>"
    msg_b = EmailMessage()
    msg_b['From']       = TEST_TO   # envoy replying
    msg_b['To']         = TEST_FROM
    msg_b['Subject']    = 'Re: Project Alpha — status update?'
    msg_b['Date']       = formatdate(timeval=time.time() - 3600, localtime=True)
    msg_b['Message-ID'] = mid_b
    msg_b['In-Reply-To'] = mid_a
    msg_b['References']  = mid_a
    msg_b.set_content(
        "Hi Alice,\n\nThe Q1 deadline looks achievable — we're about 80% done. "
        "Budget approval is still pending; I'm chasing finance. "
        "Will follow up once I have a confirmed answer.\n\nBest,\nEnvoy"
    )
    client.select_folder('Done')
    client.connection.append('Done', '()', None, msg_b.as_bytes())
    print(f"  Injected B → Done: {mid_b}")

    # Email C — trigger, Alice's follow-up, in INBOX
    mid_c = f"<thread-diag-C-{ts}@critchley.biz>"
    msg_c = EmailMessage()
    msg_c['From']       = TEST_FROM
    msg_c['To']         = TEST_TO
    msg_c['Subject']    = 'Re: Project Alpha — status update?'
    msg_c['Date']       = formatdate(localtime=True)
    msg_c['Message-ID'] = mid_c
    msg_c['In-Reply-To'] = mid_b
    msg_c['References']  = f"{mid_a} {mid_b}"
    msg_c.set_content(
        "Hi,\n\nJust following up — did you get an answer from finance? "
        "The Q1 deadline is in 3 weeks and we need to know if we can proceed.\n\n"
        "Also, can you confirm the current team size on the project?\n\nThanks,\nAlice"
    )
    client.select_folder('INBOX')
    client.connection.append('INBOX', '()', None, msg_c.as_bytes())
    print(f"  Injected C → INBOX: {mid_c}")

    return mid_c


# ── Scenario injection functions ────────────────────────────────────────────────

def inject_missing_ancestor(client: IMAPClient) -> str:
    """
    Scenario: missing-ancestor
    Inject B (Done) and C (INBOX). C references both A and B, but A is never
    injected. Tests that not_available is populated correctly with A's MID,
    and that B is still retrieved and included in the pool.
    """
    ts = int(time.time())
    mid_a = f"<thread-diag-MISSING-A-{ts}@critchley.biz>"   # never injected
    mid_b = f"<thread-diag-MISSING-B-{ts}@critchley.biz>"
    mid_c = f"<thread-diag-MISSING-C-{ts}@critchley.biz>"

    msg_b = EmailMessage()
    msg_b['From']        = TEST_TO
    msg_b['To']          = TEST_FROM
    msg_b['Subject']     = 'Re: Missing ancestor test'
    msg_b['Date']        = formatdate(timeval=time.time() - 3600, localtime=True)
    msg_b['Message-ID']  = mid_b
    msg_b['In-Reply-To'] = mid_a
    msg_b['References']  = mid_a
    msg_b.set_content("This is email B. A was never stored anywhere.")
    client.select_folder('Done')
    client.connection.append('Done', '()', None, msg_b.as_bytes())
    print(f"  Injected B → Done: {mid_b}")
    print(f"  A intentionally NOT injected: {mid_a}")

    msg_c = EmailMessage()
    msg_c['From']        = TEST_FROM
    msg_c['To']          = TEST_TO
    msg_c['Subject']     = 'Re: Missing ancestor test'
    msg_c['Date']        = formatdate(localtime=True)
    msg_c['Message-ID']  = mid_c
    msg_c['In-Reply-To'] = mid_b
    msg_c['References']  = f"{mid_a} {mid_b}"
    msg_c.set_content("Following up again. Still missing A.")
    client.select_folder('INBOX')
    client.connection.append('INBOX', '()', None, msg_c.as_bytes())
    print(f"  Injected C → INBOX: {mid_c}")

    return mid_c


def inject_first_message(client: IMAPClient) -> str:
    """
    Scenario: first-message
    Inject a single email with no In-Reply-To and no References headers.
    Tests that fetch_thread_chain returns a pool of exactly 1 with the trigger.
    """
    ts = int(time.time())
    mid = f"<thread-diag-FIRST-{ts}@critchley.biz>"

    msg = EmailMessage()
    msg['From']       = TEST_FROM
    msg['To']         = TEST_TO
    msg['Subject']    = 'Brand new topic — no thread'
    msg['Date']       = formatdate(localtime=True)
    msg['Message-ID'] = mid
    msg.set_content(
        "Hi,\n\nThis is a completely new email. No prior thread.\n\n"
        "Can you look into getting us a new supplier for widgets?\n\nThanks,\nAlice"
    )
    client.select_folder('INBOX')
    client.connection.append('INBOX', '()', None, msg.as_bytes())
    print(f"  Injected first-message → INBOX: {mid}")
    return mid


def inject_references_only(client: IMAPClient) -> str:
    """
    Scenario: references-only
    Inject A (Done) and C (INBOX). C has References to A but no In-Reply-To.
    Tests the In-Reply-To fallback path is NOT triggered, and that A is still
    fetched via References. Also tests that no email gets the 'direct parent' label.
    """
    ts = int(time.time())
    mid_a = f"<thread-diag-REFSONLY-A-{ts}@critchley.biz>"
    mid_c = f"<thread-diag-REFSONLY-C-{ts}@critchley.biz>"

    msg_a = EmailMessage()
    msg_a['From']       = TEST_FROM
    msg_a['To']         = TEST_TO
    msg_a['Subject']    = 'References-only test'
    msg_a['Date']       = formatdate(timeval=time.time() - 7200, localtime=True)
    msg_a['Message-ID'] = mid_a
    msg_a.set_content("Email A — the original.")
    client.select_folder('Done')
    client.connection.append('Done', '()', None, msg_a.as_bytes())
    print(f"  Injected A → Done: {mid_a}")

    msg_c = EmailMessage()
    msg_c['From']       = TEST_FROM
    msg_c['To']         = TEST_TO
    msg_c['Subject']    = 'Re: References-only test'
    msg_c['Date']       = formatdate(localtime=True)
    msg_c['Message-ID'] = mid_c
    # Deliberately NO In-Reply-To
    msg_c['References'] = mid_a
    msg_c.set_content("Email C — has References but no In-Reply-To.")
    client.select_folder('INBOX')
    client.connection.append('INBOX', '()', None, msg_c.as_bytes())
    print(f"  Injected C → INBOX: {mid_c}")

    return mid_c


def inject_broken_irt(client: IMAPClient) -> str:
    """
    Scenario: broken-irt
    Inject A (Done) and C (INBOX). C has:
      References: <A>
      In-Reply-To: <X>   (X is a completely unknown MID, never injected)
    Tests that X appears in not_available, A is still fetched, and the
    'direct parent' label correctly goes to X's entry (absent) not A.
    """
    ts = int(time.time())
    mid_a = f"<thread-diag-BROKEN-A-{ts}@critchley.biz>"
    mid_x = f"<thread-diag-BROKEN-X-{ts}@critchley.biz>"   # never injected
    mid_c = f"<thread-diag-BROKEN-C-{ts}@critchley.biz>"

    msg_a = EmailMessage()
    msg_a['From']       = TEST_FROM
    msg_a['To']         = TEST_TO
    msg_a['Subject']    = 'Broken IRT test'
    msg_a['Date']       = formatdate(timeval=time.time() - 7200, localtime=True)
    msg_a['Message-ID'] = mid_a
    msg_a.set_content("Email A — in References but not In-Reply-To.")
    client.select_folder('Done')
    client.connection.append('Done', '()', None, msg_a.as_bytes())
    print(f"  Injected A → Done: {mid_a}")
    print(f"  X intentionally NOT injected: {mid_x}")

    msg_c = EmailMessage()
    msg_c['From']        = TEST_FROM
    msg_c['To']          = TEST_TO
    msg_c['Subject']     = 'Re: Broken IRT test'
    msg_c['Date']        = formatdate(localtime=True)
    msg_c['Message-ID']  = mid_c
    msg_c['In-Reply-To'] = mid_x   # broken — not in References
    msg_c['References']  = mid_a
    msg_c.set_content("Email C — In-Reply-To points to unknown X, References points to A.")
    client.select_folder('INBOX')
    client.connection.append('INBOX', '()', None, msg_c.as_bytes())
    print(f"  Injected C → INBOX: {mid_c}")

    return mid_c


def inject_duplicate_mids(client: IMAPClient) -> str:
    """
    Scenario: duplicate-mids
    Inject A (Done) and C (INBOX). C's References lists A's MID twice.
    Tests that the deduplication (seen set) prevents A from being fetched
    twice or appearing twice in the pool.
    """
    ts = int(time.time())
    mid_a = f"<thread-diag-DUP-A-{ts}@critchley.biz>"
    mid_c = f"<thread-diag-DUP-C-{ts}@critchley.biz>"

    msg_a = EmailMessage()
    msg_a['From']       = TEST_FROM
    msg_a['To']         = TEST_TO
    msg_a['Subject']    = 'Duplicate MID test'
    msg_a['Date']       = formatdate(timeval=time.time() - 3600, localtime=True)
    msg_a['Message-ID'] = mid_a
    msg_a.set_content("Email A.")
    client.select_folder('Done')
    client.connection.append('Done', '()', None, msg_a.as_bytes())
    print(f"  Injected A → Done: {mid_a}")

    msg_c = EmailMessage()
    msg_c['From']        = TEST_FROM
    msg_c['To']          = TEST_TO
    msg_c['Subject']     = 'Re: Duplicate MID test'
    msg_c['Date']        = formatdate(localtime=True)
    msg_c['Message-ID']  = mid_c
    msg_c['In-Reply-To'] = mid_a
    # Duplicate A in References
    msg_c['References']  = f"{mid_a} {mid_a}"
    msg_c.set_content("Email C — References contains A's MID twice.")
    client.select_folder('INBOX')
    client.connection.append('INBOX', '()', None, msg_c.as_bytes())
    print(f"  Injected C → INBOX: {mid_c}")

    return mid_c


def inject_agent_reply_chain(client: IMAPClient) -> str:
    """
    Scenario: agent-reply-chain
    Simulates the real-world pattern where Envoy's own sent confirmation emails
    must be read to recover which note keys were written.

    Thread:
      A (Sent) — agent confirmation: "I wrote the note at envoy/writing/fog-poem"
      B (Sent) — agent confirmation: "I revised it at envoy/writing/fog-poem-v2"
      C (INBOX, trigger) — user follow-up: "can you send me both poems?"

    B is the In-Reply-To direct parent.
    A is an earlier agent reply — only visible if agent-sent emails are upgraded.

    The test verifies that both A and B are upgraded to full body (not headers-only),
    giving Envoy the information it needs to find the exact note keys without guessing.
    """
    ts = int(time.time())
    mid_a = f"<thread-diag-AGENTREPLY-A-{ts}@critchley.biz>"
    mid_b = f"<thread-diag-AGENTREPLY-B-{ts}@critchley.biz>"
    mid_c = f"<thread-diag-AGENTREPLY-C-{ts}@critchley.biz>"

    # A — agent's first confirmation (From=TEST_TO i.e. the agent address)
    msg_a = EmailMessage()
    msg_a['From']       = TEST_TO    # agent
    msg_a['To']         = TEST_FROM  # user
    msg_a['Subject']    = 'Re: Creative writing request'
    msg_a['Date']       = formatdate(timeval=time.time() - 7200, localtime=True)
    msg_a['Message-ID'] = mid_a
    msg_a.set_content(
        "Hi,\n\nI've written the fog poem and stored it at: envoy/writing/fog-poem\n\nBest,\nEnvoy"
    )
    client.select_folder('Sent')
    client.connection.append('Sent', '()', None, msg_a.as_bytes())
    print(f"  Injected A (agent reply 1) → Sent: {mid_a}")

    # B — agent's second confirmation (From=TEST_TO)
    msg_b = EmailMessage()
    msg_b['From']        = TEST_TO
    msg_b['To']          = TEST_FROM
    msg_b['Subject']     = 'Re: Creative writing request'
    msg_b['Date']        = formatdate(timeval=time.time() - 3600, localtime=True)
    msg_b['Message-ID']  = mid_b
    msg_b['In-Reply-To'] = mid_a
    msg_b['References']  = mid_a
    msg_b.set_content(
        "Hi,\n\nRevision done. Stored the updated poem at: envoy/writing/fog-poem-v2\n\nBest,\nEnvoy"
    )
    client.select_folder('Sent')
    client.connection.append('Sent', '()', None, msg_b.as_bytes())
    print(f"  Injected B (agent reply 2) → Sent: {mid_b}")

    # C — user follow-up trigger (INBOX)
    msg_c = EmailMessage()
    msg_c['From']        = TEST_FROM
    msg_c['To']          = TEST_TO
    msg_c['Subject']     = 'Re: Creative writing request'
    msg_c['Date']        = formatdate(localtime=True)
    msg_c['Message-ID']  = mid_c
    msg_c['In-Reply-To'] = mid_b
    msg_c['References']  = f"{mid_a} {mid_b}"
    msg_c.set_content(
        "Hi,\n\nCan you send me both poems you wrote — the original and the revision?\n\nThanks"
    )
    client.select_folder('INBOX')
    client.connection.append('INBOX', '()', None, msg_c.as_bytes())
    print(f"  Injected C (user follow-up) → INBOX: {mid_c}")

    return mid_c


# ── Pool rendering ─────────────────────────────────────────────────────────────

def render_pool_summary(pool: list, not_available: set) -> str:
    """Plain-text summary of the thread pool for the console."""
    lines = [f"\n{'='*60}", "THREAD POOL SUMMARY", f"{'='*60}"]
    lines.append(f"Pool size: {len(pool)} email(s)  |  Not found: {len(not_available)}")
    for i, em in enumerate(pool, 1):
        has_body = em.get('body') is not None
        body_label = "FULL BODY" if has_body else "headers-only"
        mid = em.get('message_id', '?')
        label = "trigger" if i == 1 else "ancestor"
        lines.append(
            f"  #{i} [{label}] {body_label}\n"
            f"      From:    {em.get('from', '?')}\n"
            f"      Subject: {em.get('subject', '?')}\n"
            f"      Date:    {em.get('date', '?')}\n"
            f"      MID:     {mid}\n"
            f"      folder:  {em.get('imap_folder', '?')}"
        )
    if not_available:
        lines.append(f"\nNot available: {', '.join(f'<{m}>' for m in not_available)}")
    return '\n'.join(lines)


def render_llm_context(pool: list, not_available: set) -> str:
    """
    Render the portion of the LLM context that represents the thread chain —
    exactly as call_llm() would present it, but without the surrounding system
    prompt, notes, and iteration metadata.
    """
    from orchestrator import EmailCache

    lines = [
        "=" * 70,
        "RENDERED LLM CONTEXT — thread chain emails",
        "(This is what the LLM receives. Surrounding system prompt, start notes,",
        " iteration metadata, and gathered notes are not shown here.)",
        "=" * 70,
        "",
    ]

    # Compute parent-in-pool map (same logic as call_llm)
    trigger = pool[0] if pool else {}
    irt_raw = trigger.get('in_reply_to', '').strip()
    irt_mid = EmailCache._key(irt_raw) if irt_raw else None
    pool_mids = {EmailCache._key(em.get('message_id', '')): i for i, em in enumerate(pool, 1)}

    for i, em in enumerate(pool, 1):
        if i == 1:
            label = "Email"
        else:
            this_mid = EmailCache._key(em.get('message_id', ''))
            label = "Thread message (direct parent)" if this_mid == irt_mid else "Thread message"

        lines.append(f"〶 {label} #{i}")
        lines.append(f"From: {em.get('from', '')}")
        lines.append(f"To: {em.get('to', '')}")
        if em.get('cc'):
            lines.append(f"CC: {em['cc']}")
        lines.append(f"Subject: {em.get('subject', '')}")
        lines.append(f"Date: {em.get('date', '')}")
        lines.append(f"Message-ID: {em.get('message_id', '')}")

        irt = em.get('in_reply_to', '')
        if irt:
            parent_mid = EmailCache._key(irt)
            parent_qid = pool_mids.get(parent_mid)
            parent_ref = f" (Quick-ID #{parent_qid})" if parent_qid else ""
            lines.append(f"In-Reply-To: {irt}{parent_ref}")

        refs = em.get('references', '')
        if refs:
            lines.append(f"References: {refs}")

        body = em.get('body')
        if body is None:
            lines.append(
                f"\n[Headers only — request add_emails: ['#{i}'] to upgrade this"
                f" email to full body. The Quick-ID #{i} will remain unchanged.]"
            )
        else:
            lines.append(f"\nBody:\n{body.strip()}")

        lines.append("")

    if not_available:
        lines.append("〶 Thread ancestors not found")
        lines.append("These Message-IDs were referenced in the thread chain but")
        lines.append("could not be found in any IMAP folder (not available in mailbox):")
        for mid in not_available:
            lines.append(f"  <{mid}>")
        lines.append("")

    return '\n'.join(lines)


# ── Ask semantic check ─────────────────────────────────────────────────────────

def run_ask_check(context_file: str, output_file: str):
    """Submit the rendered context to ask for semantic validation."""
    system_prompt = (
        "You are an experienced AI assistant being tested as part of an email "
        "orchestration system. You will be shown the thread-chain context that "
        "would be presented to you in a real run. Evaluate it from the perspective "
        "of the model receiving it: is the conversation structure clear? Can you "
        "tell who said what and in what order? Do the Quick-IDs, labels, and "
        "headers-only annotations make sense? Would you be able to act on this "
        "correctly? Be honest about anything confusing or missing."
    )
    question = (
        "You are looking at the email thread context you would receive as the "
        "Envoy AI agent. Does this make sense as a conversation? "
        "Can you understand the thread structure and what is being asked of you? "
        "Is there anything in the presentation that would confuse you or cause you "
        "to make a mistake? What would you do next?"
    )
    cmd = [
        sys.executable, ASK_SCRIPT,
        context_file,
        '-s', system_prompt,
        '-q', question,
        '-m', 'gpt-5.3-chat-latest',
        '-o', output_file,
    ]
    print(f"\nRunning ask semantic check...")
    result = subprocess.run(cmd, capture_output=True, text=True, cwd='/home/john/py/ask')
    if result.returncode != 0:
        print(f"  ask failed: {result.stderr[-500:]}", file=sys.stderr)
    else:
        print(f"  Ask response saved to {output_file}")
    return result.returncode == 0


# ── Helpers ────────────────────────────────────────────────────────────────────

def find_trigger(client: IMAPClient, folder_list: list, trigger_mid: str,
                 default_folder: str = 'INBOX') -> dict:
    """Locate a trigger email by Message-ID across all folders."""
    search_order = [default_folder, 'INBOX'] + [
        f for f in folder_list if f not in (default_folder, 'INBOX')
    ]
    for folder in search_order:
        try:
            client.select_folder(folder)
            imap_ids = client.search(f'HEADER Message-ID "{trigger_mid}"')
            if not imap_ids:
                clean = trigger_mid.strip('<> ')
                imap_ids = client.search(f'HEADER Message-ID "<{clean}>"')
            if imap_ids:
                raw = client.fetch(imap_ids[0])
                trigger_email = parse_email_message(raw)
                trigger_email['imap_id'] = imap_ids[0]
                trigger_email['imap_folder'] = folder
                print(f"  Found trigger in '{folder}': {trigger_email['subject']!r}")
                return trigger_email
        except Exception:
            pass
    print(f"ERROR: could not find {trigger_mid!r} in any folder", file=sys.stderr)
    sys.exit(1)


def run_standard(client, folder_list, trigger_email, ask: bool, label: str = ''):
    """Build thread chain, render pool summary and LLM context, optionally run ask."""
    print(f"\nBuilding thread chain for: {trigger_email['message_id']}")
    cache = EmailCache()
    pool, not_available = fetch_thread_chain(client, trigger_email, cache, folder_list)

    print(render_pool_summary(pool, not_available))

    context_text = render_llm_context(pool, not_available)
    suffix = f'_{label}' if label else ''
    context_file = f'/tmp/thread_chain_diag{suffix}_context.txt'
    with open(context_file, 'w') as f:
        f.write(context_text)
    print(f"\nRendered LLM context saved to {context_file}")
    print("\n" + context_text)

    if ask:
        output_file = f'/tmp/thread_chain_diag{suffix}_ask.txt'
        ok = run_ask_check(context_file, output_file)
        if ok:
            print("\n" + "=" * 60)
            print("ASK SEMANTIC VALIDATION RESPONSE")
            print("=" * 60)
            print(open(output_file).read())

    return pool, not_available, cache


# ── Scenario runners ────────────────────────────────────────────────────────────

def scenario_baseline(client, folder_list, ask):
    print("\n━━ SCENARIO: baseline ━━")
    print("3-email thread A→B→C, all present. Expect pool=3, not_available=0.")
    trigger_mid = inject_thread(client)
    time.sleep(0.5)
    trigger_email = find_trigger(client, folder_list, trigger_mid)
    pool, not_available, _ = run_standard(client, folder_list, trigger_email, ask, 'baseline')
    # Assertions
    ok = len(pool) == 3 and len(not_available) == 0
    print(f"\n{'PASS' if ok else 'FAIL'}: pool={len(pool)} (want 3), not_available={len(not_available)} (want 0)")
    return ok


def scenario_missing_ancestor(client, folder_list, ask):
    print("\n━━ SCENARIO: missing-ancestor ━━")
    print("C references A+B, only B injected. Expect pool=2 (C+B), not_available={A}.")
    trigger_mid = inject_missing_ancestor(client)
    time.sleep(0.5)
    trigger_email = find_trigger(client, folder_list, trigger_mid)
    pool, not_available, _ = run_standard(client, folder_list, trigger_email, ask, 'missing_ancestor')
    ok = len(pool) == 2 and len(not_available) == 1
    print(f"\n{'PASS' if ok else 'FAIL'}: pool={len(pool)} (want 2), not_available={len(not_available)} (want 1)")
    return ok


def scenario_first_message(client, folder_list, ask):
    print("\n━━ SCENARIO: first-message ━━")
    print("Single email, no In-Reply-To or References. Expect pool=1, not_available=0.")
    trigger_mid = inject_first_message(client)
    time.sleep(0.5)
    trigger_email = find_trigger(client, folder_list, trigger_mid)
    pool, not_available, _ = run_standard(client, folder_list, trigger_email, ask, 'first_message')
    ok = len(pool) == 1 and len(not_available) == 0
    print(f"\n{'PASS' if ok else 'FAIL'}: pool={len(pool)} (want 1), not_available={len(not_available)} (want 0)")
    return ok


def scenario_references_only(client, folder_list, ask):
    print("\n━━ SCENARIO: references-only ━━")
    print("C has References→A but no In-Reply-To. Expect pool=2, no 'direct parent' label.")
    trigger_mid = inject_references_only(client)
    time.sleep(0.5)
    trigger_email = find_trigger(client, folder_list, trigger_mid)
    pool, not_available, _ = run_standard(client, folder_list, trigger_email, ask, 'references_only')
    # No In-Reply-To on trigger means no 'direct parent' label in context
    context_text = render_llm_context(pool, not_available)
    has_direct_parent_label = 'direct parent' in context_text
    ok = len(pool) == 2 and len(not_available) == 0 and not has_direct_parent_label
    print(f"\n{'PASS' if ok else 'FAIL'}: pool={len(pool)} (want 2), not_available={len(not_available)} (want 0), "
          f"direct-parent-label={has_direct_parent_label} (want False)")
    return ok


def scenario_broken_irt(client, folder_list, ask):
    print("\n━━ SCENARIO: broken-irt ━━")
    print("C has In-Reply-To→X (unknown), References→A. Expect pool=2 (C+A), not_available={X}.")
    trigger_mid = inject_broken_irt(client)
    time.sleep(0.5)
    trigger_email = find_trigger(client, folder_list, trigger_mid)
    pool, not_available, _ = run_standard(client, folder_list, trigger_email, ask, 'broken_irt')
    # X should be in not_available; A should be in pool
    ok = len(pool) == 2 and len(not_available) == 1
    print(f"\n{'PASS' if ok else 'FAIL'}: pool={len(pool)} (want 2), not_available={len(not_available)} (want 1)")
    return ok


def scenario_upgrade_sim(client, folder_list, ask):
    """
    Simulate what happens when the LLM requests add_emails: ['#3'].
    Shows the before (headers-only) and after (full body) renders side by side.
    """
    print("\n━━ SCENARIO: upgrade-sim ━━")
    print("Build baseline thread, then simulate upgrade of #3 (headers-only→full body).")
    trigger_mid = inject_thread(client)
    time.sleep(0.5)
    trigger_email = find_trigger(client, folder_list, trigger_mid)

    cache = EmailCache()
    pool, not_available = fetch_thread_chain(client, trigger_email, cache, folder_list)
    print(render_pool_summary(pool, not_available))

    # Before: render with #3 headers-only
    before_text = render_llm_context(pool, not_available)
    print("\n── BEFORE upgrade (iteration 1 context) ──")
    print(before_text)

    # Simulate upgrade: fetch full body for pool[2] (#3), update in-place
    target = pool[2] if len(pool) >= 3 else None
    upgraded = False
    if target and target.get('body') is None:
        imap_id = target.get('imap_id')
        folder  = target.get('imap_folder', 'INBOX')
        if imap_id:
            try:
                client.select_folder(folder)
                raw = client.fetch(imap_id)
                full = parse_email_message(raw)
                full['imap_id']     = imap_id
                full['imap_folder'] = folder
                target.update(full)   # in-place mutation — Quick-IDs unchanged
                upgraded = True
                print(f"\n  Upgraded #3 to full body (simulating add_emails response).")
            except Exception as e:
                print(f"\n  Upgrade failed: {e}", file=sys.stderr)

    after_text = render_llm_context(pool, not_available)
    print("\n── AFTER upgrade (iteration 2 context) ──")
    print(after_text)

    # Verify: #3 now has body, pool length unchanged, Quick-IDs stable
    ok = upgraded and pool[2].get('body') is not None and len(pool) == 3
    print(f"\n{'PASS' if ok else 'FAIL'}: upgraded={upgraded}, pool[2] has body={pool[2].get('body') is not None}, "
          f"pool size={len(pool)} (want 3)")
    return ok


def scenario_folder_restore(client, folder_list, ask):
    """
    Verify that fetch_thread_chain restores client.current_folder on exit.
    """
    print("\n━━ SCENARIO: folder-restore ━━")
    print("Select INBOX, run fetch_thread_chain (searches many folders), verify folder restored.")
    trigger_mid = inject_thread(client)
    time.sleep(0.5)
    trigger_email = find_trigger(client, folder_list, trigger_mid)

    # Establish a known folder state
    client.select_folder('INBOX')
    folder_before = client.current_folder
    print(f"  Folder before: {folder_before!r}")

    cache = EmailCache()
    pool, not_available = fetch_thread_chain(client, trigger_email, cache, folder_list)
    folder_after = client.current_folder
    print(f"  Folder after:  {folder_after!r}")

    ok = folder_after == folder_before
    print(f"\n{'PASS' if ok else 'FAIL'}: folder_before={folder_before!r}, folder_after={folder_after!r}")
    return ok


def scenario_duplicate_mids(client, folder_list, ask):
    print("\n━━ SCENARIO: duplicate-mids ━━")
    print("C's References lists A's MID twice. Expect pool=2, A appears once.")
    trigger_mid = inject_duplicate_mids(client)
    time.sleep(0.5)
    trigger_email = find_trigger(client, folder_list, trigger_mid)
    pool, not_available, _ = run_standard(client, folder_list, trigger_email, ask, 'duplicate_mids')
    # A should appear exactly once in pool
    ok = len(pool) == 2 and len(not_available) == 0
    print(f"\n{'PASS' if ok else 'FAIL'}: pool={len(pool)} (want 2), not_available={len(not_available)} (want 0)")
    return ok


def scenario_agent_reply_chain(client, folder_list, ask):
    """
    Verify that Envoy's own sent confirmation emails are discoverable via the
    References chain in the Sent folder — without any in-memory auto-upgrade.

    With proper References headers on outgoing emails, fetch_thread_chain finds
    A and B in the Sent folder by searching the MIDs from C's References field.
    B is the In-Reply-To direct parent so gets upgraded to full body automatically.
    A is headers-only — the LLM can request add_emails if it needs the body.

    This is the correct design: the Sent folder is the persistent record; the
    thread chain naturally traverses it just as it does INBOX, Done, etc.
    """
    print("\n━━ SCENARIO: agent-reply-chain ━━")
    print("A and B in Sent folder. B (direct parent) → full body. A → headers-only (discoverable).")
    trigger_mid = inject_agent_reply_chain(client)
    time.sleep(0.5)
    trigger_email = find_trigger(client, folder_list, trigger_mid)
    pool, not_available, _ = run_standard(client, folder_list, trigger_email, ask, 'agent_reply_chain')

    # pool[0]=C (trigger, full body), pool[1]=B (direct parent, upgraded), pool[2]=A (headers-only)
    pool_size_ok = len(pool) == 3
    b_found = len(pool) > 1
    a_found = len(pool) > 2
    b_has_body = pool[1].get('body') is not None if b_found else False
    a_headers_only = pool[2].get('body') is None if a_found else False

    ok = pool_size_ok and b_found and b_has_body and a_found and a_headers_only
    print(f"\n{'PASS' if ok else 'FAIL'}: pool={len(pool)} (want 3), "
          f"B found+full-body={b_found and b_has_body}, A found+headers-only={a_found and a_headers_only}")
    return ok


SCENARIOS = {
    'baseline':           scenario_baseline,
    'missing-ancestor':   scenario_missing_ancestor,
    'first-message':      scenario_first_message,
    'references-only':    scenario_references_only,
    'broken-irt':         scenario_broken_irt,
    'upgrade-sim':        scenario_upgrade_sim,
    'folder-restore':     scenario_folder_restore,
    'duplicate-mids':     scenario_duplicate_mids,
    'agent-reply-chain':  scenario_agent_reply_chain,
}


# ── Main ───────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('message_id', nargs='?', help='Message-ID to test against')
    parser.add_argument('--inject',   action='store_true', help='Inject a synthetic test thread first')
    parser.add_argument('--ask',      action='store_true', help='Run ask semantic validation on the rendered context')
    parser.add_argument('--folder',   default='INBOX',     help='IMAP folder to fetch trigger from')
    parser.add_argument('--scenario', choices=list(SCENARIOS) + ['all'],
                        help='Run a named test scenario (or "all")')
    args = parser.parse_args()

    with IMAPClient(IMAP_HOST) as client:
        folder_list = client.list_folders()

        # ── Named scenario mode ─────────────────────────────────────────────
        if args.scenario:
            if args.scenario == 'all':
                names = list(SCENARIOS)
            else:
                names = [args.scenario]

            results = {}
            for name in names:
                results[name] = SCENARIOS[name](client, folder_list, args.ask)

            print("\n" + "=" * 60)
            print("SCENARIO RESULTS")
            print("=" * 60)
            for name, passed in results.items():
                print(f"  {'PASS' if passed else 'FAIL'}  {name}")
            total = len(results)
            passed = sum(results.values())
            print(f"\n{passed}/{total} passed")
            return

        # ── Legacy mode (direct message-id or inject + run) ─────────────────
        trigger_mid = args.message_id

        if args.inject:
            print("Injecting synthetic thread...")
            trigger_mid = inject_thread(client)
            print(f"  Trigger Message-ID: {trigger_mid}")
            time.sleep(0.5)

        if trigger_mid:
            trigger_email = find_trigger(client, folder_list, trigger_mid, args.folder)
        else:
            print(f"Fetching most recent unread from {args.folder}...")
            client.select_folder(args.folder)
            imap_ids = client.search('UNSEEN')
            if not imap_ids:
                print("No unread emails found. Use --inject to create a test thread.", file=sys.stderr)
                sys.exit(1)
            raw = client.fetch(imap_ids[-1])
            trigger_email = parse_email_message(raw)
            trigger_email['imap_id'] = imap_ids[-1]
            trigger_email['imap_folder'] = args.folder
            print(f"  Using: {trigger_email['subject']!r} from {trigger_email['from']!r}")

        run_standard(client, folder_list, trigger_email, args.ask)


if __name__ == '__main__':
    main()
