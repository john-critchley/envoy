#!/usr/bin/env python3
"""
Targeted tests for inbox drain helpers in orchestrator.py.

Covers:
  1) Subject normalization for grouping keys
  2) Header scan groups unread mail and sets $EnvoyAnalysed
  3) Header scan falls back to plain UNSEEN when UNKEYWORD is unsupported
  4) Drain session note write format and key prefix
  5) Group ordering keeps continuation emails first, then grouped order
"""

import re
import sys
from unittest.mock import patch

from orchestrator import (
    ENVOY_ANALYSED_FLAG,
    _normalize_subject_for_grouping,
    canonical_start_note_keys,
    fetch_emails_by_imap_ids,
    list_note_keys,
    order_emails_by_drain_groups,
    scan_inbox_headers_for_drain,
    write_drain_session_note,
)


failures = []


def check(case, condition, msg):
    if not condition:
        failures.append(f"  Case {case}: {msg}")


class FakeClient:
    def __init__(self, ids, fail_unkeyword=False):
        self.ids = ids
        self.fail_unkeyword = fail_unkeyword
        self.selected = []
        self.search_calls = []
        self.flag_calls = []

    def select_folder(self, folder):
        self.selected.append(folder)

    def search(self, criteria):
        self.search_calls.append(criteria)
        if self.fail_unkeyword and 'UNKEYWORD' in criteria:
            raise RuntimeError('UNKEYWORD unsupported')
        return self.ids

    def set_flags(self, imap_id, flags):
        self.flag_calls.append((imap_id, tuple(flags)))


def main():
    # Case 0: notes bootstrap is mandatory, ordered, and deduplicated
    check(0, canonical_start_note_keys() == ['', 'README', 'envoy/start'],
          f"unexpected default bootstrap: {canonical_start_note_keys()!r}")
    check(0, canonical_start_note_keys(['README', 'custom/start', '']) ==
          ['', 'README', 'custom/start'],
          f"unexpected custom bootstrap: {canonical_start_note_keys(['README', 'custom/start', ''])!r}")
    with patch('orchestrator.notes_client.list_docs', return_value=['', 'README', 'CONTENTS', 'envoy']):
        check(0, list_note_keys() == ['', 'README', 'CONTENTS', 'envoy'],
              f"unexpected note-key listing: {list_note_keys()!r}")

    # Case 1: subject normalization
    key = _normalize_subject_for_grouping(' Re: Fwd:  Project   Update  ')
    check(1, key == 'project update', f"unexpected normalized key: {key!r}")

    # Case 2: scan/group/flag path with UNKEYWORD support
    ids = [b'2', b'1', b'3']
    client = FakeClient(ids)

    headers = {
        b'2': {'subject': 'Re: Topic A', 'date': '2026-04-08 11:02', 'message_id': '<m2>'},
        b'1': {'subject': 'Topic B', 'date': '2026-04-08 11:01', 'message_id': '<m1>'},
        b'3': {'subject': 'Fwd: topic a', 'date': '2026-04-08 11:00', 'message_id': '<m3>'},
    }

    def fake_fetch_headers(_client, imap_id, folder):
        out = dict(headers[imap_id])
        out['folder'] = folder
        return out

    with patch('orchestrator._fetch_headers_only', side_effect=fake_fetch_headers):
        groups = scan_inbox_headers_for_drain(client, folder='INBOX')

    check(2, client.search_calls and 'UNKEYWORD' in client.search_calls[0],
          f"expected UNKEYWORD search first, got {client.search_calls}")
    check(2, len(groups) == 2, f"expected 2 groups, got {len(groups)}")
    check(2, groups[0]['group_key'] == 'topic a', f"first group key unexpected: {groups[0]['group_key']!r}")
    check(2, [e['message_id'] for e in groups[0]['emails']] == ['<m3>', '<m2>'],
          f"topic a group not date-sorted: {groups[0]['emails']}")
    check(2, len(client.flag_calls) == 3, f"expected 3 set_flags calls, got {len(client.flag_calls)}")
    check(2, all(fc[1] == (ENVOY_ANALYSED_FLAG,) for fc in client.flag_calls),
          f"expected {ENVOY_ANALYSED_FLAG} flags, got {client.flag_calls}")

    # Case 3: fallback search when UNKEYWORD unsupported
    fallback_client = FakeClient([b'1'], fail_unkeyword=True)
    with patch('orchestrator._fetch_headers_only', side_effect=fake_fetch_headers):
        _ = scan_inbox_headers_for_drain(fallback_client, folder='INBOX')

    check(3, len(fallback_client.search_calls) == 2,
          f"expected 2 search calls on fallback, got {fallback_client.search_calls}")
    check(3, fallback_client.search_calls[-1] == 'UNSEEN',
          f"expected fallback search UNSEEN, got {fallback_client.search_calls[-1]!r}")

    # Case 4: drain note write format
    sample_groups = [
        {
            'group_key': 'topic a',
            'emails': [
                {'message_id': '<ma>', 'from': 'a@example.com', 'subject': 'Topic A', 'date': '2026-04-08'},
            ],
        }
    ]

    captured = {}

    def fake_write_doc(key, note):
        captured['key'] = key
        captured['note'] = note
        return {'status': 'ok'}

    with patch('orchestrator.notes_client.write_doc', side_effect=fake_write_doc):
        note_key = write_drain_session_note(sample_groups)

    check(4, note_key.startswith('envoy/drain/'), f"unexpected note key: {note_key!r}")
    check(4, re.match(r'^envoy/drain/\d{8}T\d{6}Z$', note_key) is not None,
          f"note key format unexpected: {note_key!r}")
    check(4, captured.get('key') == note_key, f"write_doc key mismatch: {captured}")
    check(4, captured.get('note', {}).get('title') == 'Envoy Inbox Drain Session',
          f"note title mismatch: {captured.get('note')}")

    # Case 5: ordering by continuation first then group order
    emails = [
        {'message_id': '<m1>', 'subject': 'Topic B'},
        {'message_id': '<m2>', 'subject': 'Topic A', 'continuation': {'type': 'continuation'}},
        {'message_id': '<m3>', 'subject': 'Topic A'},
    ]
    groups = [
        {'group_key': 'topic a', 'emails': [{'message_id': '<m3>'}, {'message_id': '<m2>'}]},
        {'group_key': 'topic b', 'emails': [{'message_id': '<m1>'}]},
    ]
    ordered = order_emails_by_drain_groups(emails, groups)
    mids = [e['message_id'] for e in ordered]
    check(5, mids == ['<m2>', '<m3>', '<m1>'], f"unexpected ordering: {mids}")

    # Case 6: fetch full emails directly by scanned IMAP IDs
    class FetchClient:
        def __init__(self):
            self.selected = []
            self.fetched = []

        def select_folder(self, folder):
            self.selected.append(folder)

        def fetch(self, msg_id):
            self.fetched.append(msg_id)
            return b'raw-bytes'

    fc = FetchClient()

    def fake_parse(_raw):
        return {'message_id': '<m-fetch>', 'subject': 'Fetched'}

    with patch('orchestrator.parse_email_message', side_effect=fake_parse):
        out = fetch_emails_by_imap_ids(fc, 'INBOX', [b'9', b'10'])

    check(6, fc.selected == ['INBOX'], f"expected INBOX select, got {fc.selected}")
    check(6, fc.fetched == [b'9', b'10'], f"unexpected fetched IDs: {fc.fetched}")
    check(6, len(out) == 2, f"expected 2 fetched emails, got {len(out)}")
    check(6, all(e.get('imap_folder') == 'INBOX' for e in out), f"imap_folder not set: {out}")
    check(6, [e.get('imap_id') for e in out] == [b'9', b'10'], f"imap_id mapping wrong: {out}")

    print()
    if failures:
        print(f"FAIL — {len(failures)} failure(s):")
        for f in failures:
            print(f)
        return 1

    print('PASS — inbox drain helper tests passed')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
