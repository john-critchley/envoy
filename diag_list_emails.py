#!/usr/bin/env python3
"""
Diagnostic: list all emails in every IMAP folder, showing Date and Subject.

Uses the same IMAPClient and host as orchestrator.py.
"""

import sys
import argparse
import imaplib
from imap_client import IMAPClient

IMAP_HOST = 'imap'


def fetch_headers(client: IMAPClient, folders: list) -> None:
    print(f"Found {len(folders)} folder(s)\n")

    for folder in folders:
        try:
            _, count = client.select_folder(folder)
        except imaplib.IMAP4.error as e:
            print(f"[{folder}]  (could not select: {e})\n")
            continue

        if count == 0:
            print(f"[{folder}]  (empty)\n")
            continue

        message_ids = client.search('ALL')
        print(f"[{folder}]  ({count} message(s))")

        for msg_id in message_ids:
            status, data = client.connection.fetch(
                msg_id, '(FLAGS BODY.PEEK[HEADER.FIELDS (DATE SUBJECT)])'
            )
            if status != 'OK' or not data or data[0] is None:
                print(f"  #{msg_id.decode()}  (header fetch failed)")
                continue

            # data[0] is the FLAGS+header line, data[1] is the closing ')'
            flags_and_header = data[0][0].decode('utf-8', errors='replace') if isinstance(data[0], tuple) else ''
            seen = '\\Seen' in flags_and_header
            read_marker = 'READ  ' if seen else 'UNREAD'

            raw = data[0][1] if isinstance(data[0], tuple) else b''
            date = ''
            subject = ''
            for line in raw.decode('utf-8', errors='replace').splitlines():
                if line.lower().startswith('date:'):
                    date = line[5:].strip()
                elif line.lower().startswith('subject:'):
                    subject = line[8:].strip()

            print(f"  #{msg_id.decode():<5}  {read_marker}  {date:<35}  {subject}")

        print()


def main():
    parser = argparse.ArgumentParser(description='List emails by folder with read status')
    parser.add_argument('folder', nargs='?', help='IMAP folder to list (default: all folders)')
    args = parser.parse_args()

    try:
        with IMAPClient(IMAP_HOST) as client:
            print(f"Connected to {IMAP_HOST}\n")
            folders = [args.folder] if args.folder else client.list_folders()
            fetch_headers(client, folders)
    except KeyError as e:
        print(f"Error: {e}", file=sys.stderr)
        print("Check ~/.netrc has credentials for the IMAP host", file=sys.stderr)
        sys.exit(1)
    except imaplib.IMAP4.error as e:
        print(f"IMAP error: {e}", file=sys.stderr)
        sys.exit(1)
    except Exception:
        raise


if __name__ == '__main__':
    main()
