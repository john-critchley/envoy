#!/usr/bin/env python3
"""
Send a test email to envoy@critchley.biz via sendmail.

Usage:
    python3 send_test_email.py "Subject line" "Body text"
    python3 send_test_email.py  (uses defaults)
"""

import sys
import subprocess
import argparse
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

FROM = 'envoy_test@critchley.biz'
TO   = 'envoy@critchley.biz'


def send(subject: str, body: str):
    msg = EmailMessage()
    msg['From'] = FROM
    msg['To'] = TO
    msg['Subject'] = subject
    msg['Date'] = formatdate(localtime=True)
    msg['Message-ID'] = make_msgid(domain='critchley.biz')
    msg.set_content(body)

    raw = msg.as_bytes()
    subprocess.run(['/usr/sbin/sendmail', '-t'], input=raw, check=True)
    print(f"Sent: {subject!r}")
    print(f"  From: {FROM}")
    print(f"  To:   {TO}")
    print(f"  Message-ID: {msg['Message-ID']}")


def main():
    parser = argparse.ArgumentParser(description='Send a test email to Envoy')
    parser.add_argument('subject', nargs='?',
                        default='Please list all IMAP folders and their email counts',
                        help='Email subject')
    parser.add_argument('body', nargs='?',
                        default=(
                            'Please check all of your IMAP folders and report:\n'
                            '- The name of each folder\n'
                            '- How many emails are in each one\n'
                            '- The subject of the most recent email in each folder\n'
                        ),
                        help='Email body')
    args = parser.parse_args()

    try:
        send(args.subject, args.body)
    except subprocess.CalledProcessError as e:
        print(f"sendmail failed: {e}", file=sys.stderr)
        sys.exit(1)
    except Exception:
        raise


if __name__ == '__main__':
    main()
