#!/usr/bin/env python3
"""
Scan all IMAP emails for attachments and print a summary of attachment types and filenames.
Does NOT modify, delete, or mark any emails as read.

Usage:
    python3 scan_attachments.py
"""
import sys
import imaplib
from imap_client import IMAPClient
from email import policy
from email.parser import BytesParser
from collections import Counter, defaultdict

IMAP_HOST = 'imap'

def count_attachments(raw_messages):
    """
    Count attachments in a list of raw RFC822 message bytes.
    Returns (summary, filenames, total_emails, total_with_attachments).
    """
    summary = Counter()
    filenames = defaultdict(Counter)
    total_emails = 0
    total_with_attachments = 0
    for raw in raw_messages:
        if not raw:
            continue
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        total_emails += 1
        if msg.is_multipart():
            for part in msg.walk():
                cdisp = part.get_content_disposition()
                if cdisp == 'attachment':
                    ctype = part.get_content_type()
                    fname = part.get_filename() or '(no filename)'
                    summary[ctype] += 1
                    filenames[ctype][fname] += 1
                    total_with_attachments += 1
    return summary, filenames, total_emails, total_with_attachments


def scan_attachments():
    raw_messages = []
    with IMAPClient(IMAP_HOST) as client:
        folders = client.list_folders()
        print(f"Scanning {len(folders)} folder(s)...\n")
        for folder in folders:
            try:
                _, count = client.select_folder(folder)
            except imaplib.IMAP4.error as e:
                print(f"[{folder}]  (could not select: {e})\n")
                continue
            if count == 0:
                continue
            message_ids = client.search('ALL')
            for msg_id in message_ids:
                # Use BODY.PEEK to avoid marking as read
                status, data = client.connection.fetch(msg_id, '(BODY.PEEK[])')
                if status != 'OK' or not data or data[0] is None:
                    continue
                raw = data[0][1] if isinstance(data[0], tuple) else b''
                raw_messages.append(raw)

    summary, filenames, total_emails, total_with_attachments = count_attachments(raw_messages)
    print(f"\nScanned {total_emails} emails.")
    print(f"Found {total_with_attachments} attachments.")
    print("\nAttachment type summary:")
    for ctype, count in summary.most_common():
        print(f"  {ctype}: {count}")
        for fname, fcount in filenames[ctype].most_common():
            print(f"    - {fname} ({fcount})")


if __name__ == '__main__':
    scan_attachments()
