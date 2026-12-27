#!/usr/bin/env python3
"""
Move mail from the envoy mailbox on pomelo (a Maildir fed by UUCP/Postfix)
into Envoy's trusted IMAP folder, and index external mail in the message store.
A message stays in new/ until the append succeeds.
"""
import os
import smtplib
import sys
from email import policy
from email.message import EmailMessage
from email.parser import BytesHeaderParser
from email.utils import parseaddr
from pathlib import Path

import mail_store
from imap_client import IMAPClient
from uucp_addr import TRUSTED_FOLDER, ENVOY_UUCP_FROM, is_envoy

MAILDIR = Path(os.environ.get('ENVOY_UUCP_MAILDIR', Path.home() / 'Mail' / 'envoy'))
IMAP_HOST = 'mail.critchley.biz'
NOTIFY = 'john@pomelo'


def machine_made(raw: bytes) -> bool:
    """Bounces, auto-replies and Envoy's own mail must never start work."""
    msg = BytesHeaderParser(policy=policy.compat32).parsebytes(raw)
    sender = parseaddr(str(msg.get('From', '')))[1].lower()
    return (str(msg.get('Return-Path', '')).strip() == '<>'
            or msg.get('X-Jex-Job') is not None          # job output is not a command
            or sender.split('@')[0].split('!')[-1] == 'jex'
            or sender.split('@')[0].split('!')[-1] == 'mailer-daemon'
            or str(msg.get('Auto-Submitted', 'no')).strip().lower() != 'no'
            or is_envoy(sender))


def notify_clash(result: dict) -> None:
    msg = EmailMessage()
    msg['From'], msg['To'] = ENVOY_UUCP_FROM, NOTIFY
    msg['Subject'] = 'Envoy: two different messages used one Message-ID'
    msg.set_content(f'ID {result["original"]} was used again with different content.\n'
                    f'The later one is now {result["id"]}. I will not act on the old ID without asking.\n')
    try:
        with smtplib.SMTP('localhost', 25, timeout=30) as smtp:
            smtp.send_message(msg)
    except Exception as e:
        print(f'could not send clash notice: {e}')


def move_new(client, maildir: Path = MAILDIR, store=None) -> int:
    moved = 0
    for path in sorted((maildir / 'new').iterdir()):
        raw = path.read_bytes()
        if machine_made(raw):
            print(f'ignored automatic mail {path.name}')
        else:
            result = mail_store.check(raw, TRUSTED_FOLDER, store)
            if result['status'] != 'repeat':
                client.append(TRUSTED_FOLDER, result['raw'])
                mail_store.commit(result, TRUSTED_FOLDER, store)
                moved += 1
                if result['status'] == 'clash':
                    notify_clash(result)
        path.rename(maildir / 'cur' / (path.name + ':2,S'))
    return moved


def main():
    with IMAPClient(IMAP_HOST) as client:
        if TRUSTED_FOLDER not in client.list_folders():
            client.create_folder(TRUSTED_FOLDER)
        new = MAILDIR / 'new'
        if new.is_dir() and any(new.iterdir()):
            print(f'moved {move_new(client)} message(s) to {TRUSTED_FOLDER}')
        indexed = mail_store.index_external(client, notify_clash)
        if indexed:
            print(f'indexed {indexed} external message(s)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
