#!/usr/bin/env python3
"""
Test 2: send_continuation_email() -> parse_email_message() round-trip.

Intercepts SMTP so nothing is actually sent. Verifies all continuation
state fields survive the MIME encode/decode cycle intact.
"""
import sys
from unittest.mock import patch, MagicMock
from orchestrator import send_continuation_email, parse_email_message

captured_bytes = []

class FakeSMTP:
    def __init__(self, *a, **kw): pass
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def send_message(self, msg):
        captured_bytes.append(msg.as_bytes())

original_email = {
    'message_id': '<orig-1@critchley.biz>',
    'subject': 'Test subject with unicode \u2014 em dash',
    'from': 'user@example.com',
}

with patch('smtplib.SMTP', FakeSMTP):
    send_continuation_email(
        original_email=original_email,
        iteration=3,
        total_iterations=7,
        working_note='## Plan\n- step 1\n- step 2\n\nUnicode: \u2019caf\u00e9\u2019',
        gathered_notes=[{'key': 'envoy/foo'}, {'key': 'envoy/bar'}],
        gathered_emails=[{'message_id': '<e1@x>', 'imap_folder': 'INBOX'}],
        failed_fetches={'envoy/missing': 2},
        attempted_searches=['query1', 'query2'],
        bundle_key='envoy/bundle/xyz',
        current_phase='responding',
        idle_count=1,
    )

assert captured_bytes, "No MIME bytes captured — FakeSMTP not called"

parsed = parse_email_message(captured_bytes[0])

assert 'continuation' in parsed, "No 'continuation' key in parsed email"
c = parsed['continuation']

failures = []

def check(field, expected, actual):
    if actual != expected:
        failures.append(f"  {field}: expected {expected!r}, got {actual!r}")

check('type',                 'continuation',                    c.get('type'))
check('original_message_id', '<orig-1@critchley.biz>',          c.get('original_message_id'))
check('original_subject',    'Test subject with unicode \u2014 em dash', c.get('original_subject'))
check('original_from',       'user@example.com',                c.get('original_from'))
check('iteration',           3,                                  c.get('iteration'))
check('total_iterations',    7,                                  c.get('total_iterations'))
check('working_note',        '## Plan\n- step 1\n- step 2\n\nUnicode: \u2019caf\u00e9\u2019', c.get('working_note'))
check('gathered_note_keys',  ['envoy/foo', 'envoy/bar'],        c.get('gathered_note_keys'))
check('gathered_email_refs', [{'message_id': '<e1@x>', 'folder': 'INBOX'}], c.get('gathered_email_refs'))
check('failed_fetches',      {'envoy/missing': 2},              c.get('failed_fetches'))
check('attempted_searches',  ['query1', 'query2'],              c.get('attempted_searches'))
check('bundle_key',          'envoy/bundle/xyz',                c.get('bundle_key'))
check('current_phase',       'responding',                      c.get('current_phase'))
check('idle_count',          1,                                  c.get('idle_count'))

if failures:
    print("FAIL — field mismatches:")
    for f in failures:
        print(f)
    sys.exit(1)
else:
    print("PASS — all fields round-tripped correctly")
