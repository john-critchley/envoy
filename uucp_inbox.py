#!/usr/bin/env python3
"""
Move mail from the envoy mailbox on pomelo (a Maildir fed by UUCP/Postfix)
into Envoy's trusted IMAP folder.  A message stays in new/ until the append succeeds.
"""
import os
import sys
from pathlib import Path

from imap_client import IMAPClient
from uucp_addr import TRUSTED_FOLDER

MAILDIR = Path(os.environ.get('ENVOY_UUCP_MAILDIR', Path.home() / 'Mail' / 'envoy'))
IMAP_HOST = 'mail.critchley.biz'


def move_new(client, maildir: Path = MAILDIR) -> int:
    moved = 0
    for path in sorted((maildir / 'new').iterdir()):
        client.append(TRUSTED_FOLDER, path.read_bytes())
        path.rename(maildir / 'cur' / (path.name + ':2,S'))
        moved += 1
    return moved


def main():
    new = MAILDIR / 'new'
    if not new.is_dir() or not any(new.iterdir()):
        return 0
    with IMAPClient(IMAP_HOST) as client:
        if TRUSTED_FOLDER not in client.list_folders():
            client.create_folder(TRUSTED_FOLDER)
        print(f'moved {move_new(client)} message(s) to {TRUSTED_FOLDER}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
