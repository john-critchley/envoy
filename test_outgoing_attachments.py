#!/usr/bin/env python3
"""
Tests for LLM-driven outgoing email attachments.

Covers:
  1. AttachmentOut schema model — field validation and round-trip
  2. EmailOut.attachments field — default empty, populated, round-trip
  3. EnvoyResponse round-trip with nested attachments
  4. _build_message — plain email still works (no regression)
  5. _build_message — single text/plain attachment
  6. _build_message — text/csv attachment
  7. _build_message — text/x-python attachment
  8. _build_message — application/json attachment
  9. _build_message — unsupported maintype falls back to text/plain with no crash
 10. _build_message — multiple attachments in one email
 11. dispatch_immediate_actions — attachments forwarded to send_email
 12. send_confirmation_reply — attachment count appears in summary
"""
import sys
import json
import email as emaillib
from email.message import EmailMessage
from unittest.mock import patch, MagicMock

sys.path.insert(0, '.')

failures = []


def check(case, condition, msg):
    if not condition:
        failures.append(f"  Case {case}: {msg}")
        print(f"  FAIL case {case}: {msg}")


def header_val(msg_bytes, name):
    """Parse raw bytes and return a header value."""
    parsed = emaillib.message_from_bytes(msg_bytes)
    return parsed.get(name, '')


def mime_parts(msg_bytes):
    """Return list of (content_type, filename, payload_str) for all non-multipart parts."""
    parsed = emaillib.message_from_bytes(msg_bytes)
    parts = []
    if parsed.is_multipart():
        for part in parsed.walk():
            if part.get_content_maintype() == 'multipart':
                continue
            ct = part.get_content_type()
            fn = part.get_filename()
            payload = part.get_payload(decode=True)
            parts.append((ct, fn, payload.decode('utf-8', errors='replace') if payload else ''))
    else:
        ct = parsed.get_content_type()
        payload = parsed.get_payload(decode=True)
        parts.append((ct, None, payload.decode('utf-8', errors='replace') if payload else parsed.get_payload()))
    return parts


# ── Import targets ─────────────────────────────────────────────────────────────
try:
    from envoy_schema import AttachmentOut, EmailOut, EnvoyResponse
    SCHEMA_AVAILABLE = True
except ImportError as e:
    SCHEMA_AVAILABLE = False
    failures.append(f"  Import: cannot import AttachmentOut/EmailOut from envoy_schema: {e}")

try:
    from orchestrator import _build_message, dispatch_immediate_actions, send_confirmation_reply
    ORCH_AVAILABLE = True
except ImportError as e:
    ORCH_AVAILABLE = False
    failures.append(f"  Import: cannot import from orchestrator: {e}")


# ══ Schema tests ══════════════════════════════════════════════════════════════

if SCHEMA_AVAILABLE:

    # Case 1: AttachmentOut basic construction and field access
    try:
        a = AttachmentOut(filename='report.csv', content='a,b\n1,2', content_type='text/csv')
        check(1, a.filename == 'report.csv', f"filename wrong: {a.filename!r}")
        check(1, a.content == 'a,b\n1,2', f"content wrong: {a.content!r}")
        check(1, a.content_type == 'text/csv', f"content_type wrong: {a.content_type!r}")
    except Exception as e:
        failures.append(f"  Case 1: AttachmentOut construction raised: {e}")

    # Case 2: EmailOut with explicit empty attachments
    try:
        em = EmailOut(to='a@b.com', subject='Hi', body='Hello', in_reply_to='', attachments=[])
        check(2, hasattr(em, 'attachments'), "EmailOut missing 'attachments' field")
        check(2, em.attachments == [], f"empty attachments should be [] got {em.attachments!r}")
    except Exception as e:
        failures.append(f"  Case 2: EmailOut empty attachments raised: {e}")

    # Case 3: EmailOut with populated attachments
    try:
        att = AttachmentOut(filename='code.py', content='print("hi")', content_type='text/x-python')
        em = EmailOut(to='x@y.com', subject='S', body='B', in_reply_to='', attachments=[att])
        check(3, len(em.attachments) == 1, f"expected 1 attachment, got {len(em.attachments)}")
        check(3, em.attachments[0].filename == 'code.py', "attachment filename wrong")
        check(3, em.attachments[0].content_type == 'text/x-python', "attachment content_type wrong")
    except Exception as e:
        failures.append(f"  Case 3: EmailOut populated attachments raised: {e}")

    # Case 4: EnvoyResponse round-trip through JSON with nested attachments
    try:
        att = AttachmentOut(filename='out.txt', content='hello', content_type='text/plain')
        em = EmailOut(to='z@z.com', subject='T', body='B', in_reply_to='', attachments=[att])
        resp = EnvoyResponse(
            status='composing',
            add_notes=[], list_notes=False, add_emails=[], add_attachments=[], list_folders=False,
            search_emails=[], drop=[], write_notes=[], patch_notes=[],
            send_emails=[EmailOut(to='z@z.com', subject='T', body='B', in_reply_to='', attachments=[att])],
            move_emails=[], delete_emails=[], delete_notes=[],
            bundle_key='', working_note='', reasoning='test',
        )
        raw = resp.model_dump_json()
        data = json.loads(raw)
        restored = EnvoyResponse.model_validate(data)
        check(4, len(restored.send_emails) == 1, "send_emails count wrong after round-trip")
        check(4, len(restored.send_emails[0].attachments) == 1, "attachments count wrong after round-trip")
        check(4, restored.send_emails[0].attachments[0].filename == 'out.txt', "filename wrong after round-trip")
        check(4, restored.send_emails[0].attachments[0].content == 'hello', "content wrong after round-trip")
    except Exception as e:
        failures.append(f"  Case 4: EnvoyResponse round-trip raised: {e}")


# ══ _build_message tests ══════════════════════════════════════════════════════

if ORCH_AVAILABLE:

    # Case 5: plain email with no attachments — regression check
    try:
        msg = _build_message('b@b.com', 'Subj', 'Body text', 'a@a.com', '')
        raw = msg.as_bytes()
        parts = mime_parts(raw)
        body_parts = [p for p in parts if p[0] == 'text/plain' and p[2].strip() == 'Body text']
        check(5, len(body_parts) >= 1, f"plain body not found; parts: {parts}")
        att_parts = [p for p in parts if p[1] is not None]
        check(5, att_parts == [], f"unexpected attachments in plain email: {att_parts}")
    except Exception as e:
        failures.append(f"  Case 5: plain email raised: {e}")

    # Case 6: text/plain attachment
    try:
        atts = [{'filename': 'notes.txt', 'content': 'some notes', 'content_type': 'text/plain'}]
        msg = _build_message('b@b.com', 'S', 'Body', 'a@a.com', '', attachments=atts)
        parts = mime_parts(msg.as_bytes())
        att = next((p for p in parts if p[1] == 'notes.txt'), None)
        check(6, att is not None, "notes.txt attachment not found")
        check(6, att[0] == 'text/plain', f"content-type wrong: {att[0]!r}")
        check(6, 'some notes' in att[2], f"content wrong: {att[2]!r}")
    except Exception as e:
        failures.append(f"  Case 6: text/plain attachment raised: {e}")

    # Case 7: text/csv attachment
    try:
        atts = [{'filename': 'data.csv', 'content': 'col1,col2\n1,2', 'content_type': 'text/csv'}]
        msg = _build_message('b@b.com', 'S', 'Body', 'a@a.com', '', attachments=atts)
        parts = mime_parts(msg.as_bytes())
        att = next((p for p in parts if p[1] == 'data.csv'), None)
        check(7, att is not None, "data.csv attachment not found")
        check(7, att[0] == 'text/csv', f"content-type wrong: {att[0]!r}")
        check(7, 'col1,col2' in att[2], f"content wrong: {att[2]!r}")
    except Exception as e:
        failures.append(f"  Case 7: text/csv attachment raised: {e}")

    # Case 8: text/x-python attachment
    try:
        atts = [{'filename': 'fix.py', 'content': 'def foo(): pass', 'content_type': 'text/x-python'}]
        msg = _build_message('b@b.com', 'S', 'Body', 'a@a.com', '', attachments=atts)
        parts = mime_parts(msg.as_bytes())
        att = next((p for p in parts if p[1] == 'fix.py'), None)
        check(8, att is not None, "fix.py attachment not found")
        check(8, att[0] == 'text/x-python', f"content-type wrong: {att[0]!r}")
        check(8, 'def foo' in att[2], f"content wrong: {att[2]!r}")
    except Exception as e:
        failures.append(f"  Case 8: text/x-python attachment raised: {e}")

    # Case 9: unsupported maintype (e.g. image/png) falls back to text/plain, no crash
    try:
        atts = [{'filename': 'img.png', 'content': 'fake binary', 'content_type': 'image/png'}]
        import logging
        with patch('orchestrator.logger') as mock_log:
            msg = _build_message('b@b.com', 'S', 'Body', 'a@a.com', '', attachments=atts)
        parts = mime_parts(msg.as_bytes())
        att = next((p for p in parts if p[1] == 'img.png'), None)
        check(9, att is not None, "img.png attachment not found (should have fallen back)")
        check(9, att[0] == 'text/plain', f"fallback content-type wrong: {att[0]!r}")
        # logger.warning should have been called
        check(9, mock_log.warning.called, "expected logger.warning for unsupported type")
    except Exception as e:
        failures.append(f"  Case 9: unsupported type fallback raised: {e}")

    # Case 10: multiple attachments in one email
    try:
        atts = [
            {'filename': 'a.txt', 'content': 'alpha', 'content_type': 'text/plain'},
            {'filename': 'b.csv', 'content': 'x,y\n1,2', 'content_type': 'text/csv'},
            {'filename': 'c.py',  'content': 'x=1',     'content_type': 'text/x-python'},
        ]
        msg = _build_message('b@b.com', 'S', 'Body', 'a@a.com', '', attachments=atts)
        parts = mime_parts(msg.as_bytes())
        filenames = [p[1] for p in parts if p[1] is not None]
        check(10, 'a.txt' in filenames, f"a.txt missing; filenames={filenames}")
        check(10, 'b.csv' in filenames, f"b.csv missing; filenames={filenames}")
        check(10, 'c.py'  in filenames, f"c.py missing; filenames={filenames}")
        check(10, len(filenames) == 3, f"expected 3 attachment parts, got {len(filenames)}: {filenames}")
    except Exception as e:
        failures.append(f"  Case 10: multiple attachments raised: {e}")


# ══ dispatch_immediate_actions — attachments forwarded ════════════════════════

if SCHEMA_AVAILABLE and ORCH_AVAILABLE:

    # Case 11: dispatch_immediate_actions passes attachments to send_email
    try:
        att = AttachmentOut(filename='r.md', content='# Report', content_type='text/markdown')
        em = EmailOut(to='user@test.com', subject='Report', body='See attached.',
                      in_reply_to='', attachments=[att])
        resp = EnvoyResponse(
            status='composing',
            add_notes=[], list_notes=False, add_emails=[], add_attachments=[], list_folders=False,
            search_emails=[], drop=[], write_notes=[], patch_notes=[], send_emails=[em],
            move_emails=[], delete_emails=[], delete_notes=[],
            bundle_key='', working_note='', reasoning='r',
        )
        captured = {}
        def fake_send_email(client, to, subject, body, in_reply_to=None, references=None, attachments=None):
            captured['to'] = to
            captured['subject'] = subject
            captured['attachments'] = attachments

        mock_client = MagicMock()
        with patch('orchestrator.send_email', side_effect=fake_send_email):
            dispatch_immediate_actions(mock_client, resp, [], sent_to_addresses=set())

        check(11, captured.get('to') == 'user@test.com', f"to wrong: {captured.get('to')!r}")
        check(11, captured.get('attachments') is not None, "attachments not passed to send_email")
        check(11, len(captured['attachments']) == 1, f"expected 1 attachment, got {len(captured.get('attachments', []))}")
        check(11, captured['attachments'][0]['filename'] == 'r.md', f"filename wrong: {captured['attachments'][0]!r}")
        check(11, captured['attachments'][0]['content_type'] == 'text/markdown',
              f"content_type wrong: {captured['attachments'][0].get('content_type')!r}")
    except Exception as e:
        failures.append(f"  Case 11: dispatch attachments raised: {e}")

    # Case 11b: email with no attachments passes attachments=None (not empty list)
    try:
        em_no_att = EmailOut(to='x@y.com', subject='S', body='B', in_reply_to='', attachments=[])
        resp2 = EnvoyResponse(
            status='complete',
            add_notes=[], list_notes=False, add_emails=[], add_attachments=[], list_folders=False,
            search_emails=[], drop=[], write_notes=[], patch_notes=[], send_emails=[em_no_att],
            move_emails=[], delete_emails=[], delete_notes=[],
            bundle_key='', working_note='', reasoning='r',
        )
        captured2 = {}
        def fake_send2(client, to, subject, body, in_reply_to=None, references=None, attachments=None):
            captured2['attachments'] = attachments

        with patch('orchestrator.send_email', side_effect=fake_send2):
            dispatch_immediate_actions(MagicMock(), resp2, [], sent_to_addresses=set())

        check('11b', captured2.get('attachments') is None,
              f"expected attachments=None for email with no attachments, got {captured2.get('attachments')!r}")
    except Exception as e:
        failures.append(f"  Case 11b: no-attachment dispatch raised: {e}")


    # Case 12: send_confirmation_reply mentions attachment in summary
    try:
        att = AttachmentOut(filename='analysis.csv', content='x,y', content_type='text/csv')
        em = EmailOut(to='user@test.com', subject='Data', body='See attached.',
                      in_reply_to='<orig@x>', attachments=[att])
        resp = EnvoyResponse(
            status='complete',
            add_notes=[], list_notes=False, add_emails=[], add_attachments=[], list_folders=False,
            search_emails=[], drop=[], write_notes=[], patch_notes=[], send_emails=[em],
            move_emails=[], delete_emails=[], delete_notes=[],
            bundle_key='', working_note='', reasoning='done',
        )
        original_email = {
            'from': 'boss@example.com', 'subject': 'Run analysis', 'message_id': '<123@x>',
            'references': '', 'to': 'envoy@critchley.biz',
        }
        sent_bodies = []
        def fake_send3(client, to, subject, body, in_reply_to=None, references=None, attachments=None):
            sent_bodies.append(body)

        with patch('orchestrator.send_email', side_effect=fake_send3):
            send_confirmation_reply(MagicMock(), resp, original_email)

        check(12, len(sent_bodies) >= 1, "send_confirmation_reply did not send anything")
        if sent_bodies:
            body_text = sent_bodies[0]
            check(12, 'analysis.csv' in body_text,
                  f"attachment filename 'analysis.csv' not mentioned in confirmation body")
    except Exception as e:
        failures.append(f"  Case 12: confirmation reply with attachment raised: {e}")


# ── Report ─────────────────────────────────────────────────────────────────────
print()
if failures:
    print(f"FAIL — {len(failures)} failure(s):")
    for f in failures:
        print(f)
    sys.exit(1)
else:
    print("PASS — all cases passed")
