#!/usr/bin/env python3
"""
Manual test harness for the Envoy orchestrator.

Usage:
    python3 test_orchestrator.py [--inject] [--continuation] [--run]

Options:
    --inject TEXT       Inject a test email with TEXT as subject (default: quick phase test)
    --body TEXT         Email body (default: brief phase/notes question)
    --continuation FILE Read continuation JSON from FILE and inject as continuation email
    --run               Run the orchestrator after injecting
    --max-iter N        Max iterations for orchestrator run (default: 8)
    --mark-unseen ID    Mark IMAP message by sequence number as UNSEEN and exit

Scenarios:
    # Basic phase test
    python3 test_orchestrator.py --inject "Phase test" --run

    # Force continuation after 2 iterations then resume
    python3 test_orchestrator.py --inject "Multi-step task" --body "Load PROGRAMMING_RULES, ..." --run --max-iter 2
    # ... then inject continuation from Sent folder:
    python3 test_orchestrator.py --resume-latest --run
"""

import argparse
import imaplib
import json
import netrc
import sys
from email.message import EmailMessage
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate, make_msgid

IMAP_HOST = 'imap'
ENVOY_ADDR = 'envoy@critchley.biz'
TEST_FROM = 'john@critchley.biz'


def get_imap():
    secrets = netrc.netrc()
    auth = secrets.authenticators(IMAP_HOST)
    c = imaplib.IMAP4_SSL(IMAP_HOST)
    c.login(auth[0], auth[2])
    return c


def inject_email(subject, body, from_addr=TEST_FROM):
    """Inject a plain email into INBOX as UNSEEN."""
    msg = EmailMessage()
    msg['From'] = from_addr
    msg['To'] = ENVOY_ADDR
    msg['Subject'] = subject
    msg['Date'] = formatdate(localtime=True)
    mid = make_msgid(domain='critchley.biz')
    msg['Message-ID'] = mid
    msg.set_content(body)

    c = get_imap()
    c.append('INBOX', None, None, msg.as_bytes())
    # Mark as UNSEEN (some servers set Seen on APPEND)
    c.select('INBOX')
    typ, data = c.search(None, 'ALL')
    last_id = data[0].split()[-1]
    c.store(last_id, '-FLAGS', '\\Seen')
    c.logout()
    print(f'Injected: {subject!r}')
    print(f'  Message-ID: {mid}')
    print(f'  IMAP seq:   {last_id.decode()}')
    return mid, last_id


def resume_latest_continuation():
    """Find the most recent continuation email in Sent and inject into INBOX as UNSEEN."""
    c = get_imap()
    c.select('Sent')
    typ, data = c.search(None, 'ALL')
    ids = data[0].split()
    if not ids:
        print('No messages in Sent folder')
        c.logout()
        return

    # Look for continuation (has JSON attachment)
    for uid in reversed(ids):
        typ, raw = c.fetch(uid, '(RFC822)')
        raw_bytes = raw[0][1]
        from email import message_from_bytes, policy as _policy
        msg = message_from_bytes(raw_bytes)
        for part in msg.walk():
            if part.get_filename() == 'continuation.json':
                print(f'Found continuation in Sent message {uid.decode()}')
                # Inject into INBOX
                c.select('INBOX')
                c.append('INBOX', None, None, raw_bytes)
                typ2, data2 = c.search(None, 'ALL')
                last = data2[0].split()[-1]
                c.store(last, '-FLAGS', '\\Seen')
                print(f'  Injected as INBOX message {last.decode()}')
                c.logout()
                return
    print('No continuation email found in Sent')
    c.logout()


def mark_unseen(seq_id):
    """Mark an INBOX message as UNSEEN by sequence number."""
    c = get_imap()
    c.select('INBOX')
    c.store(str(seq_id), '-FLAGS', '\\Seen')
    print(f'Marked INBOX message {seq_id} as UNSEEN')
    c.logout()


def list_inbox():
    """List INBOX messages with flags."""
    c = get_imap()
    c.select('INBOX')
    typ, data = c.search(None, 'ALL')
    ids = data[0].split()
    print(f'INBOX: {len(ids)} message(s)')
    for uid in ids:
        typ, d = c.fetch(uid, '(FLAGS ENVELOPE)')
        line = d[0].decode(errors='replace')
        flags = 'UNSEEN' if '\\Seen' not in line else 'SEEN  '
        # Extract subject roughly
        subj_start = line.find('"', line.find('ENVELOPE') + 20)
        subj = line[subj_start+1:subj_start+60] if subj_start > 0 else '?'
        print(f'  [{uid.decode()}] {flags}  {subj}...')
    c.logout()


def run_orchestrator(max_iter=8):
    """Run the orchestrator."""
    import subprocess
    cmd = ['python3', 'orchestrator.py', '--max-iterations', str(max_iter)]
    print(f'\nRunning: {" ".join(cmd)}\n' + '='*60)
    result = subprocess.run(cmd, cwd='/home/john/py/envoy')
    print('='*60)
    print(f'Exit code: {result.returncode}')


def main():
    parser = argparse.ArgumentParser(description='Envoy orchestrator test harness')
    parser.add_argument('--inject', metavar='SUBJECT', help='Inject test email with this subject')
    parser.add_argument('--body', metavar='TEXT', default=(
        'Hi Envoy, please: (1) load PROGRAMMING_RULES, (2) tell me its title, '
        '(3) move this email to Done when done. Keep it very brief.'
    ), help='Email body text')
    parser.add_argument('--from', dest='from_addr', default=TEST_FROM, help='From address')
    parser.add_argument('--resume', action='store_true', help='Find latest continuation in Sent and inject it')
    parser.add_argument('--mark-unseen', type=int, metavar='ID', help='Mark INBOX seq ID as UNSEEN')
    parser.add_argument('--list', action='store_true', help='List INBOX messages')
    parser.add_argument('--run', action='store_true', help='Run orchestrator after inject')
    parser.add_argument('--max-iter', type=int, default=8, metavar='N', help='Max iterations (default 8)')
    args = parser.parse_args()

    if args.list:
        list_inbox()

    if args.mark_unseen:
        mark_unseen(args.mark_unseen)

    if args.inject:
        inject_email(args.inject, args.body, args.from_addr)

    if args.resume:
        resume_latest_continuation()

    if args.run:
        run_orchestrator(args.max_iter)


if __name__ == '__main__':
    main()
