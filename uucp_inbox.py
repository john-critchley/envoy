#!/usr/bin/env python3
"""
Take mail delivered to Envoy by UUCP (~/Mail/incoming) into its own store.

Only a request from John or one of his agents on a trusted host becomes a
command.  Nothing from Envoy itself does, nothing from or through radagast
(where Envoy's jobs run), and no mail can bring saved state with it.
A job result from radagast is matched to its job and resumes that task.
"""
import json
import os
import subprocess
import sys
from email import policy
from email.message import EmailMessage
from email.parser import BytesHeaderParser, BytesParser
from email.utils import parseaddr
from pathlib import Path

import jex_action
import mail_store
from maildir_client import MaildirClient
from uucp_addr import ENVOY_UUCP_FROM, TRUSTED_FOLDER, UUCP_HOSTS, is_envoy

INCOMING = Path(os.environ.get('ENVOY_UUCP_MAILDIR', Path.home() / 'Mail' / 'incoming'))
REQUESTERS = tuple(os.environ.get('ENVOY_REQUESTERS', 'john,claude,chatgpt').split(','))
NOTIFY = 'john@pomelo'
JOB_HOSTS = ('radagast',)     # Envoy's jobs run here: never a source of requests
_ROUTE_HEADERS = ('From', 'Sender', 'Reply-To', 'Return-Path', 'Received', 'Resent-From')


def refusal(raw: bytes) -> str:
    """Why this mail must not start work, or '' if it may."""
    msg = BytesParser(policy=policy.compat32).parsebytes(raw)
    sender = parseaddr(str(msg.get('From', '')))[1].lower()
    if (str(msg.get('Return-Path', '')).strip() == '<>'
            or msg.get('X-Jex-Job') is not None
            or str(msg.get('Auto-Submitted', 'no')).strip().lower() != 'no'
            or is_envoy(sender)
            or is_envoy(parseaddr(str(msg.get('Return-Path', '')))[1])):
        return 'automatic or from Envoy'
    for name in _ROUTE_HEADERS:
        for value in msg.get_all(name, []):
            if any(host in str(value).lower() for host in JOB_HOSTS):
                return 'from or through a job host'
    user, _, domain = sender.partition('@')
    host = domain[:-len('.critchley.biz')] if domain.endswith('.critchley.biz') else domain
    if user not in REQUESTERS or host not in UUCP_HOSTS:
        return 'sender is not one Envoy takes requests from'
    for part in msg.walk():
        if part.get_content_type() == 'application/json':
            try:
                data = json.loads(part.get_payload(decode=True) or b'')
            except ValueError:
                continue
            if isinstance(data, dict) and data.get('type') == 'continuation':
                return 'carries saved state'
    return ''


def notify_clash(result: dict) -> None:
    msg = EmailMessage()
    msg['From'], msg['To'] = ENVOY_UUCP_FROM, NOTIFY
    msg['Subject'] = 'Envoy: two different messages used one Message-ID'
    msg.set_content(f'ID {result["original"]} was used again with different content.\n'
                    f'The later one is now {result["id"]}. I will not act on the old ID without asking.\n')
    try:
        subprocess.run(['/usr/sbin/sendmail', '-oi', '-t', '-f', 'envoy@pomelo'],
                       input=msg.as_bytes(), check=True, timeout=30)
    except Exception as e:
        print(f'could not send clash notice: {e}')


def move_new(client, maildir: Path = INCOMING, store=None) -> int:
    moved = 0
    for path in sorted((maildir / 'new').iterdir()):
        raw = path.read_bytes()
        headers = BytesHeaderParser(policy=policy.compat32).parsebytes(raw)
        if headers.get('X-Jex-Job') is not None:
            print(f'{path.name}: job result: {jex_action.result(client, raw)}')
        else:
            why = refusal(raw)
            if why:
                print(f'ignored {path.name}: {why}')
            else:
                checked = mail_store.check(raw, TRUSTED_FOLDER, store)
                if checked['status'] != 'repeat':
                    # a clashing ID is stored under a new one; only the new mail is processed
                    client.append(TRUSTED_FOLDER, checked['raw'])
                    mail_store.commit(checked, TRUSTED_FOLDER, store)
                    moved += 1
                    if checked['status'] == 'clash':
                        notify_clash(checked)
        path.rename(maildir / 'cur' / (path.name + ':2,S'))
    return moved


def main():
    for sub in ('tmp', 'new', 'cur'):
        (INCOMING / sub).mkdir(parents=True, exist_ok=True, mode=0o700)
    moved = move_new(MaildirClient())
    if moved:
        print(f'accepted {moved} request(s)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
