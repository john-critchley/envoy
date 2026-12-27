#!/usr/bin/env python3
"""
Inject an email directly into Dovecot IMAP folder, bypassing sendmail/popit3.

Useful for testing the orchestrator (cron or daemon) without going through
the full Live.com -> popit3 -> Dovecot mail path.  The injected email is
indistinguishable from a normally delivered one; in daemon mode the IMAP
IDLE notification fires immediately.

Usage:
    inject_email.py "Subject line" "Body text"
    inject_email.py "Subject line"              # reads body from stdin
    inject_email.py                             # uses built-in defaults

Options:
    --from ADDR     Sender address (default: envoy_test@critchley.biz)
    --to   ADDR     Recipient address (default: envoy@critchley.biz)
    --folder NAME   IMAP folder to inject into (default: UUCP, the folder Envoy acts on)
"""

import sys
import argparse
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from imap_client import IMAPClient

IMAP_HOST    = 'mail.critchley.biz'
DEFAULT_FROM = 'envoy_test@critchley.biz'
DEFAULT_TO   = 'envoy@critchley.biz'

DEFAULT_SUBJECT = 'Test: please list all IMAP folders'
DEFAULT_BODY    = (
    'Please check all of your IMAP folders and report:\n'
    '- The name of each folder\n'
    '- How many emails are in each one\n'
    '- The subject of the most recent email in each folder\n'
)


def inject(subject: str, body: str, from_addr: str, to_addr: str, folder: str) -> str:
    """Append the message to the named IMAP folder. Returns the Message-ID."""
    msg = EmailMessage()
    msg['From']       = from_addr
    msg['To']         = to_addr
    msg['Subject']    = subject
    msg['Date']       = formatdate(localtime=True)
    msg['Message-ID'] = make_msgid(domain='critchley.biz')
    msg.set_content(body)

    with IMAPClient(IMAP_HOST) as client:
        client.select_folder(folder)
        # Append with no flags — message will be UNSEEN by default
        client.connection.append(folder, None, None, msg.as_bytes())

    return msg['Message-ID']


def main():
    parser = argparse.ArgumentParser(
        description='Inject a test email directly into Dovecot IMAP',
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument('subject', nargs='?', default=None, help='Email subject')
    parser.add_argument('body',    nargs='?', default=None,
                        help='Email body (omit to read from stdin when subject is given)')
    parser.add_argument('--from', dest='from_addr', default=DEFAULT_FROM,
                        help=f'Sender address (default: {DEFAULT_FROM})')
    parser.add_argument('--to',   dest='to_addr',   default=DEFAULT_TO,
                        help=f'Recipient address (default: {DEFAULT_TO})')
    parser.add_argument('--folder', default='UUCP',
                        help='IMAP folder to inject into (default: UUCP, the folder Envoy acts on)')
    args = parser.parse_args()

    subject = args.subject or DEFAULT_SUBJECT

    if args.body:
        body = args.body
    elif args.subject:
        # Subject given but no body — read from stdin
        print("Body (Ctrl-D when done):", file=sys.stderr)
        body = sys.stdin.read()
    else:
        body = DEFAULT_BODY

    mid = inject(subject, body, args.from_addr, args.to_addr, args.folder)
    print(f"Injected into {args.folder}: {subject!r}")
    print(f"  From:       {args.from_addr}")
    print(f"  To:         {args.to_addr}")
    print(f"  Message-ID: {mid}")


if __name__ == '__main__':
    main()
