#!/usr/bin/env python3
"""
List emails and their attachments, allowing selection by name or index, and previewing attachments in raw or filtered form.

Usage:
    python3 list_email_attachments.py
"""
import sys
import imaplib
from imap_client import IMAPClient
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
import json
import re

IMAP_HOST = 'imap'
PREVIEW_LEN = 500  # characters for preview

def filter_text(ctype, content_bytes):
    """Return filtered text for supported types, else None."""
    if ctype == 'application/json':
        try:
            obj = json.loads(content_bytes.decode(errors='replace'))
            return json.dumps(obj, indent=2)
        except Exception:
            return content_bytes.decode(errors='replace')
    if ctype == 'text/html':
        # Simple HTML to text: strip tags
        text = re.sub(r'<[^>]+>', '', content_bytes.decode(errors='replace'))
        return text
    if ctype.startswith('text/'):
        return content_bytes.decode(errors='replace')
    return None

def list_emails_with_attachments():
    with IMAPClient(IMAP_HOST) as client:
        folders = client.list_folders()
        print(f"Found {len(folders)} folder(s).\n")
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
                status, data = client.connection.fetch(msg_id, '(BODY.PEEK[])')
                if status != 'OK' or not data or data[0] is None:
                    continue
                raw = data[0][1] if isinstance(data[0], tuple) else b''
                if not raw:
                    continue
                msg = BytesParser(policy=policy.default).parsebytes(raw)
                subject = msg.get('Subject', '(no subject)')
                date = msg.get('Date', '')
                dt = ''
                try:
                    dt = parsedate_to_datetime(date).isoformat()
                except Exception:
                    dt = date
                print(f"\nEmail: {subject}\n  Date: {dt}\n  Folder: {folder}")
                attachments = []
                if msg.is_multipart():
                    for i, part in enumerate(msg.walk()):
                        cdisp = part.get_content_disposition()
                        if cdisp == 'attachment':
                            ctype = part.get_content_type()
                            fname = part.get_filename() or f'(no filename {i+1})'
                            size = len(part.get_payload(decode=True) or b'')
                            attachments.append((i+1, fname, ctype, size, part))
                    if attachments:
                        print(f"  Attachments:")
                        for idx, fname, ctype, size, _ in attachments:
                            print(f"    [{idx}] {fname}  ({ctype}, {size} bytes)")
                        # Prompt for selection
                        sel = input("    Select attachment by number or name (or Enter to skip): ").strip()
                        if sel:
                            chosen = None
                            for idx, fname, ctype, size, part in attachments:
                                if sel == str(idx) or sel == fname:
                                    chosen = (fname, ctype, part)
                                    break
                            if not chosen:
                                print("    Not found. Skipping.")
                                continue
                            fname, ctype, part = chosen
                            content = part.get_payload(decode=True) or b''
                            # Preview or filter
                            mode = input("    View as [r]aw, [f]iltered, or [p]review? (default: preview): ").strip().lower()
                            if mode == 'f':
                                filtered = filter_text(ctype, content)
                                if filtered is not None:
                                    print(f"\n--- Filtered content ({fname}) ---\n{filtered}\n--- End ---\n")
                                else:
                                    print("    No filter available for this type. Showing raw preview.")
                                    print(content[:PREVIEW_LEN])
                            elif mode == 'r':
                                print(f"\n--- Raw content ({fname}) ---\n{content[:PREVIEW_LEN]}\n--- End ---\n")
                            else:
                                # Default: preview (filtered if possible, else raw)
                                filtered = filter_text(ctype, content)
                                if filtered is not None:
                                    print(f"\n--- Preview (filtered) ---\n{filtered[:PREVIEW_LEN]}\n--- End ---\n")
                                else:
                                    print(f"\n--- Preview (raw) ---\n{content[:PREVIEW_LEN]}\n--- End ---\n")
    print("\nDone.")

if __name__ == '__main__':
    list_emails_with_attachments()
