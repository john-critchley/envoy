#!/usr/bin/env python3
"""
Test 3: filter_text() unit tests.

6 cases with exact expected output verification.
Pure function, no I/O.
"""
import sys
import json
from list_email_attachments import filter_text

failures = []

def check(case, condition, msg):
    if not condition:
        failures.append(f"  Case {case}: {msg}")


# ── Case 1: application/json — valid JSON → pretty-printed ───────────────────
input_json = b'{"b": 2, "a": 1}'
expected = json.dumps({"b": 2, "a": 1}, indent=2)
out = filter_text('application/json', input_json)
check(1, out == expected, f"expected {expected!r}, got {out!r}")


# ── Case 2: application/json — invalid JSON → raw decoded string ─────────────
input_bad = b'{ not valid json !!!'
expected = '{ not valid json !!!'
out = filter_text('application/json', input_bad)
check(2, out == expected, f"expected {expected!r}, got {out!r}")


# ── Case 3: text/html — tags stripped, text preserved exactly ────────────────
input_html = b'<p>Hello <b>world</b></p>'
expected = 'Hello world'
out = filter_text('text/html', input_html)
check(3, out == expected, f"expected {expected!r}, got {out!r}")


# ── Case 4: text/plain — returned as-is ──────────────────────────────────────
input_plain = b'plain text content'
out = filter_text('text/plain', input_plain)
check(4, out == 'plain text content', f"expected 'plain text content', got {out!r}")


# ── Case 5: text/csv — decoded exactly, no transformation ────────────────────
input_csv = b'name,age\nAlice,30\nBob,25'
expected = 'name,age\nAlice,30\nBob,25'
out = filter_text('text/csv', input_csv)
check(5, out == expected, f"expected {expected!r}, got {out!r}")


# ── Case 6: binary types → None ──────────────────────────────────────────────
check(6, filter_text('image/png', b'\x89PNG\r\n') is None, "image/png should return None")
check(6, filter_text('application/pdf', b'%PDF-1.4') is None, "application/pdf should return None")
check(6, filter_text('application/octet-stream', b'\x00\x01') is None, "octet-stream should return None")


# ── Report ────────────────────────────────────────────────────────────────────
if failures:
    print("FAIL:")
    for f in failures:
        print(f)
    sys.exit(1)
else:
    print("PASS — all 6 cases passed")
