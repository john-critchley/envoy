#!/usr/bin/env python3
"""
Test 1: parse_email_message() unit tests.

5 cases covering continuation detection, non-continuation JSON,
malformed JSON, plain single-part email, and multiple mixed attachments.
No live IMAP needed.
"""
import sys
import json
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.application import MIMEApplication
from email.mime.base import MIMEBase
from orchestrator import parse_email_message

failures = []

def check(case, condition, msg):
    if not condition:
        failures.append(f"  Case {case}: {msg}")

def make_multipart(body_text, attachments):
    """Build a multipart MIME message. attachments: list of (ctype, filename, content_bytes, disposition)."""
    msg = MIMEMultipart()
    msg['From'] = 'sender@example.com'
    msg['To'] = 'envoy@critchley.biz'
    msg['Subject'] = 'Test'
    msg['Message-ID'] = '<test@example.com>'
    msg.attach(MIMEText(body_text, 'plain'))
    for ctype, filename, content, disposition in attachments:
        maintype, subtype = ctype.split('/', 1)
        part = MIMEBase(maintype, subtype)
        part.set_payload(content)
        import email.encoders
        email.encoders.encode_base64(part)
        part.add_header('Content-Disposition', disposition, filename=filename)
        msg.attach(part)
    return msg.as_bytes()


# ── Case 1: valid continuation attachment ────────────────────────────────────
cont_data = {
    'type': 'continuation',
    'iteration': 2,
    'total_iterations': 5,
    'working_note': 'hello',
    'gathered_note_keys': ['envoy/x'],
}
raw = make_multipart('body text', [
    ('application/json', 'continuation.json', json.dumps(cont_data).encode(), 'attachment'),
])
parsed = parse_email_message(raw)
check(1, 'continuation' in parsed, "'continuation' key missing")
check(1, parsed.get('continuation', {}).get('iteration') == 2, "iteration != 2")
check(1, parsed.get('continuation', {}).get('type') == 'continuation', "type != continuation")
check(1, parsed.get('body', '').strip() == 'body text', f"body wrong: {parsed.get('body')!r}")


# ── Case 2: JSON attachment without type=continuation ────────────────────────
other_json = {'some': 'data', 'type': 'other'}
raw = make_multipart('plain body', [
    ('application/json', 'data.json', json.dumps(other_json).encode(), 'attachment'),
])
parsed = parse_email_message(raw)
check(2, 'continuation' not in parsed, "continuation should NOT be set for non-continuation JSON")
check(2, parsed.get('body', '').strip() == 'plain body', "body wrong")


# ── Case 3: malformed JSON attachment ────────────────────────────────────────
try:
    raw = make_multipart('body', [
        ('application/json', 'bad.json', b'{ not valid json !!!', 'attachment'),
    ])
    parsed = parse_email_message(raw)
    check(3, 'continuation' not in parsed, "continuation should not be set for invalid JSON")
except Exception as e:
    failures.append(f"  Case 3: raised exception: {e}")


# ── Case 4: plain single-part email ──────────────────────────────────────────
from email.message import EmailMessage
msg = EmailMessage()
msg['From'] = 'a@b.com'
msg['To'] = 'c@d.com'
msg['Subject'] = 'Simple'
msg['Message-ID'] = '<simple@test>'
msg.set_content('Just a plain email.')
parsed = parse_email_message(msg.as_bytes())
check(4, 'continuation' not in parsed, "continuation should not be set for plain email")
check(4, 'Just a plain email.' in parsed.get('body', ''), f"body wrong: {parsed.get('body')!r}")
check(4, parsed.get('subject') == 'Simple', "subject wrong")


# ── Case 5: multiple attachments — PDF + continuation JSON ───────────────────
cont_data2 = {'type': 'continuation', 'iteration': 4, 'total_iterations': 9, 'working_note': ''}
raw = make_multipart('body', [
    ('application/pdf', 'report.pdf', b'%PDF-1.4 fake content', 'attachment'),
    ('application/json', 'continuation.json', json.dumps(cont_data2).encode(), 'attachment'),
])
try:
    parsed = parse_email_message(raw)
    check(5, 'continuation' in parsed, "'continuation' missing when mixed with PDF")
    check(5, parsed['continuation']['iteration'] == 4, "iteration wrong in mixed case")
except Exception as e:
    failures.append(f"  Case 5: raised exception: {e}")


# ── Report ────────────────────────────────────────────────────────────────────
if failures:
    print("FAIL:")
    for f in failures:
        print(f)
    sys.exit(1)
else:
    print("PASS — all 5 cases passed")
