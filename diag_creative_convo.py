#!/usr/bin/env python3
"""
Simulate a 3-turn creative writing conversation with the live Envoy daemon.

Thread storyline:
  Email 1: Ask Envoy to write a short poem about fog at night.
           Store at envoy/writing/fog-poem.
  Email 2: Give feedback — poem is too placid, make it unsettling,
           add a lone figure lost in the fog. Revise to envoy/writing/fog-poem-v2.
  Email 3: Reference back to the original request AND the revision.
           Ask for a contrasting prose piece: the moment the fog lifts,
           sharp morning clarity. Store at envoy/writing/morning-prose.

Each email is injected into IMAP INBOX. The running daemon picks it up.
We poll until the email leaves INBOX (daemon moved it to Done), then
read the note before injecting the next email.

Usage:
    python3 diag_creative_convo.py
"""

import os
import sys
import time
from email.message import EmailMessage
from email.utils import formatdate

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from imap_client import IMAPClient

IMAP_HOST  = 'imap'
FROM_ADDR  = 'john@critchley.biz'
TO_ADDR    = 'envoy@critchley.biz'
POLL_INTERVAL = 5    # seconds between INBOX checks
POLL_TIMEOUT  = 300  # give up after 5 minutes per email


# ── IMAP helpers ────────────────────────────────────────────────────────────────

def inject_email(client: IMAPClient, subject: str, body: str,
                 in_reply_to: str = None, references: list = None) -> str:
    """Append an email to INBOX and return its Message-ID."""
    ts = int(time.time())
    mid = f"<creative-convo-{ts}@critchley.biz>"

    msg = EmailMessage()
    msg['From']       = FROM_ADDR
    msg['To']         = TO_ADDR
    msg['Subject']    = subject
    msg['Date']       = formatdate(localtime=True)
    msg['Message-ID'] = mid
    if in_reply_to:
        msg['In-Reply-To'] = in_reply_to
    if references:
        msg['References'] = ' '.join(references)
    msg.set_content(body)

    client.select_folder('INBOX')
    client.connection.append('INBOX', '()', None, msg.as_bytes())
    return mid


def is_unseen(client: IMAPClient, mid: str) -> bool:
    """Return True if the Message-ID is still UNSEEN in INBOX (not yet processed)."""
    try:
        client.select_folder('INBOX')
        # Search for this specific MID that is still unread
        imap_ids = client.search(f'UNSEEN HEADER Message-ID "{mid}"')
        return bool(imap_ids)
    except Exception:
        return False


def wait_for_processing(client: IMAPClient, mid: str, label: str) -> bool:
    """
    Poll until the email is marked Seen (daemon processed it).
    Returns True if processed within timeout, False if timed out.
    """
    print(f"\n  Waiting for daemon to process {label}...", flush=True)
    deadline = time.time() + POLL_TIMEOUT
    while time.time() < deadline:
        if not is_unseen(client, mid):
            print(f"  Done — {label} marked Seen by daemon.", flush=True)
            return True
        time.sleep(POLL_INTERVAL)
        print(".", end='', flush=True)
    print(f"\n  TIMEOUT: {label} still unread after {POLL_TIMEOUT}s", file=sys.stderr)
    return False


def read_note(key: str) -> str:
    """Read a note via the notes CLI, return plain text or empty string."""
    import subprocess
    result = subprocess.run(['notes', 'read', key], capture_output=True, text=True)
    if result.returncode == 0:
        return result.stdout.strip()
    return f"(note not found: {key})"


def print_note(key: str):
    content = read_note(key)
    print(f"\n{'─'*60}")
    print(f"NOTE: {key}")
    print('─'*60)
    print(content)
    print('─'*60)


# ── Email bodies ────────────────────────────────────────────────────────────────

EMAIL_1_SUBJECT = "Creative writing request — fog poem"

EMAIL_1_BODY = """\
Hi Envoy,

I'd like you to write a short poem about fog at night. The atmosphere \
should feel dense and disorienting — the kind of fog that swallows \
street lamps and muffles sound.

Please keep it to 12 lines or fewer. Use free verse.

Once you've written it, store it in the notes system at key:
    envoy/writing/fog-poem

Please reply to this email confirming you've written and stored the poem.

Thanks,
John
"""

EMAIL_2_SUBJECT = "Re: Creative writing request — fog poem"

EMAIL_2_BODY = """\
Hi Envoy,

I've read the fog poem you stored in notes. It's a good start but \
it feels too tranquil — as though the fog is simply beautiful rather \
than threatening.

I'd like you to revise it with these changes:

  1. Introduce a lone figure in the fog — someone who may be lost, \
or who we can't quite make out. Their presence should be unsettling.
  2. The tone should shift from atmosphere to unease. The fog \
conceals something.
  3. Keep the same general length (12 lines or fewer) and free verse form.

Store the revised poem at:
    envoy/writing/fog-poem-v2

Please reply confirming the revision is done and briefly describe \
what changed.

Thanks,
John
"""

EMAIL_3_SUBJECT = "Re: Creative writing request — fog poem"

EMAIL_3_BODY = """\
Hi Envoy,

This has been an interesting writing exchange. To recap where we are:

  - In my first email I asked for a fog poem with a dense, \
disorienting atmosphere.
  - You wrote it, and I gave feedback that the tone was too tranquil.
  - In your revision you added a lone figure and shifted toward unease.

Now I'd like a contrasting piece. I want you to write a short prose \
passage — not poetry this time — about the moment the fog lifts. \
The contrast I'm after: sharp, clear morning light arriving after \
a night of the kind of fog you wrote about. Everything that was \
hidden is now visible and ordinary. The unsettling quality dissolves.

Keep the prose to 150 words or fewer. It should feel like relief, \
but with a faint residual strangeness — as if you're not quite sure \
whether what you saw in the fog was real.

Store the prose at:
    envoy/writing/morning-prose

Please reply when done.

Thanks,
John
"""


# ── Main ────────────────────────────────────────────────────────────────────────

def main():
    print("=" * 60)
    print("ENVOY CREATIVE CONVERSATION SIMULATION")
    print("=" * 60)
    print(f"  From: {FROM_ADDR}")
    print(f"  To:   {TO_ADDR}")
    print(f"  Daemon: running (PID in daemon.pid)")
    print()

    with IMAPClient(IMAP_HOST) as client:

        # ── Turn 1: fog poem ────────────────────────────────────────────────
        print("━━ TURN 1: Fog poem request ━━")
        mid_1 = inject_email(client, EMAIL_1_SUBJECT, EMAIL_1_BODY)
        print(f"  Injected Email 1: {mid_1}")

        ok = wait_for_processing(client, mid_1, "Email 1")
        if not ok:
            print("Aborting — daemon did not process Email 1 in time.", file=sys.stderr)
            sys.exit(1)

        print_note('envoy/writing/fog-poem')

        # ── Turn 2: feedback and revision ───────────────────────────────────
        print("\n━━ TURN 2: Feedback — make it unsettling ━━")
        mid_2 = inject_email(
            client,
            EMAIL_2_SUBJECT,
            EMAIL_2_BODY,
            in_reply_to=mid_1,
            references=[mid_1],
        )
        print(f"  Injected Email 2: {mid_2}")

        ok = wait_for_processing(client, mid_2, "Email 2")
        if not ok:
            print("Aborting — daemon did not process Email 2 in time.", file=sys.stderr)
            sys.exit(1)

        print_note('envoy/writing/fog-poem-v2')

        # ── Turn 3: contrasting prose ────────────────────────────────────────
        print("\n━━ TURN 3: Contrasting prose — fog lifts ━━")
        mid_3 = inject_email(
            client,
            EMAIL_3_SUBJECT,
            EMAIL_3_BODY,
            in_reply_to=mid_2,
            references=[mid_1, mid_2],
        )
        print(f"  Injected Email 3: {mid_3}")

        ok = wait_for_processing(client, mid_3, "Email 3")
        if not ok:
            print("Aborting — daemon did not process Email 3 in time.", file=sys.stderr)
            sys.exit(1)

        print_note('envoy/writing/morning-prose')

    # ── Final summary ─────────────────────────────────────────────────────────
    print("\n" + "=" * 60)
    print("CONVERSATION COMPLETE — FINAL STATE OF ALL THREE NOTES")
    print("=" * 60)
    print_note('envoy/writing/fog-poem')
    print_note('envoy/writing/fog-poem-v2')
    print_note('envoy/writing/morning-prose')


if __name__ == '__main__':
    main()
