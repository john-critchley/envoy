#!/usr/bin/env python3
"""
Test 4: scan_attachments.py smoke test.

Tests count_attachments() directly with fabricated MIME messages.
4 cases: single attachment, no attachment, inline (not counted), multiple attachments.
No live IMAP needed.
"""
import sys
import json
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.base import MIMEBase
from email.mime.application import MIMEApplication
import email.encoders
from scan_attachments import count_attachments

failures = []

def check(case, condition, msg):
    if not condition:
        failures.append(f"  Case {case}: {msg}")

def make_msg(body_text, parts):
    """Build a multipart MIME message. parts: list of (ctype, filename, content, disposition)."""
    msg = MIMEMultipart()
    msg['From'] = 'a@b.com'
    msg['To'] = 'c@d.com'
    msg['Subject'] = 'Test'
    msg.attach(MIMEText(body_text, 'plain'))
    for ctype, filename, content, disposition in parts:
        maintype, subtype = ctype.split('/', 1)
        part = MIMEBase(maintype, subtype)
        part.set_payload(content)
        email.encoders.encode_base64(part)
        part.add_header('Content-Disposition', disposition, filename=filename)
        msg.attach(part)
    return msg.as_bytes()

def make_plain(body_text):
    from email.message import EmailMessage
    msg = EmailMessage()
    msg['From'] = 'a@b.com'
    msg['To'] = 'c@d.com'
    msg['Subject'] = 'Plain'
    msg.set_content(body_text)
    return msg.as_bytes()


# ── Case 1: single PDF attachment ─────────────────────────────────────────────
raw = make_msg('see attached', [('application/pdf', 'report.pdf', b'%PDF fake', 'attachment')])
summary, filenames, total, with_att = count_attachments([raw])
check(1, total == 1,                              f"total_emails: expected 1, got {total}")
check(1, with_att == 1,                           f"total_with_attachments: expected 1, got {with_att}")
check(1, summary['application/pdf'] == 1,         f"pdf count: expected 1, got {summary['application/pdf']}")
check(1, filenames['application/pdf']['report.pdf'] == 1,
      f"filename count wrong: {dict(filenames['application/pdf'])}")


# ── Case 2: plain email with no attachments ────────────────────────────────────
raw = make_plain('just text, no attachments')
summary, filenames, total, with_att = count_attachments([raw])
check(2, total == 1,    f"total_emails: expected 1, got {total}")
check(2, with_att == 0, f"total_with_attachments: expected 0, got {with_att}")
check(2, len(summary) == 0, f"summary should be empty, got {dict(summary)}")


# ── Case 3: inline image — NOT counted as attachment ─────────────────────────
raw = make_msg('body', [('image/png', 'photo.png', b'\x89PNG', 'inline')])
summary, filenames, total, with_att = count_attachments([raw])
check(3, total == 1,    f"total_emails: expected 1, got {total}")
check(3, with_att == 0, f"inline image should not count as attachment, got {with_att}")
check(3, len(summary) == 0, f"summary should be empty for inline parts, got {dict(summary)}")


# ── Case 4: two attachments in one email ──────────────────────────────────────
raw = make_msg('two attachments', [
    ('application/pdf', 'doc1.pdf', b'%PDF one', 'attachment'),
    ('application/pdf', 'doc2.pdf', b'%PDF two', 'attachment'),
])
summary, filenames, total, with_att = count_attachments([raw])
check(4, total == 1,                      f"total_emails: expected 1, got {total}")
check(4, with_att == 2,                   f"total_with_attachments: expected 2, got {with_att}")
check(4, summary['application/pdf'] == 2, f"pdf count: expected 2, got {summary['application/pdf']}")
check(4, filenames['application/pdf']['doc1.pdf'] == 1, "doc1.pdf count wrong")
check(4, filenames['application/pdf']['doc2.pdf'] == 1, "doc2.pdf count wrong")


# ── Report ────────────────────────────────────────────────────────────────────
if failures:
    print("FAIL:")
    for f in failures:
        print(f)
    sys.exit(1)
else:
    print("PASS — all 4 cases passed")
