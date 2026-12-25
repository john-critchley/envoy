#!/usr/bin/env python3
"""
Tests for patch_notes / PatchNotesAction — schema and dispatch.

Covers:
  1.  PatchNotesAction — basic construction, all fields
  2.  PatchNotesAction — nullable optional fields (block, index, fields)
  3.  PatchNotesAction — round-trip through JSON
  4.  PatchNotesAction — extra fields rejected (strict mode)
  5.  EnvoyResponse includes patch_notes in required (OpenAI strict mode)
  6.  dispatch — append_block calls patch_doc with correct args
  7.  dispatch — replace_block passes index
  8.  dispatch — patch_meta passes fields, no block/index
  9.  dispatch — delete_block passes index, no block
 10.  dispatch — patch_doc error response recorded in gather_results
 11.  dispatch — patch_doc exception recorded in gather_results
 12.  dispatch — multiple patches all dispatched
 13.  dispatch — empty patch_notes list skips patch_doc entirely
"""
import sys
import json
from unittest.mock import patch, MagicMock, call

sys.path.insert(0, '.')

failures = []


def check(case, condition, msg):
    if not condition:
        failures.append(f"  Case {case}: {msg}")
        print(f"  FAIL case {case}: {msg}")


# ── Imports ────────────────────────────────────────────────────────────────────

try:
    from envoy_schema import PatchNotesAction, EnvoyResponse
    SCHEMA_AVAILABLE = True
except ImportError as e:
    SCHEMA_AVAILABLE = False
    failures.append(f"  Import: cannot import PatchNotesAction from envoy_schema: {e}")

try:
    from orchestrator import dispatch_immediate_actions
    ORCH_AVAILABLE = True
except ImportError as e:
    ORCH_AVAILABLE = False
    failures.append(f"  Import: cannot import dispatch_immediate_actions: {e}")


def _make_response(**kwargs):
    """Build a minimal EnvoyResponse, overriding fields with kwargs."""
    defaults = dict(
        status='working',
        add_notes=[], list_notes=False, add_emails=[], add_attachments=[], list_folders=False,
        search_emails=[], drop=[], write_notes=[], patch_notes=[],
        send_emails=[], move_emails=[], delete_emails=[], delete_notes=[],
        bundle_key='', working_note='', reasoning='test',
    )
    defaults.update(kwargs)
    return EnvoyResponse(**defaults)


# ══ Schema tests ══════════════════════════════════════════════════════════════

if SCHEMA_AVAILABLE:

    # Case 1: basic construction with all fields populated
    try:
        p = PatchNotesAction(
            key='my/note',
            op='append_block',
            block={'para': ['Hello.']},
            index=None,
            fields=None,
        )
        check(1, p.key == 'my/note', f"key wrong: {p.key!r}")
        check(1, p.op == 'append_block', f"op wrong: {p.op!r}")
        check(1, p.block == {'para': ['Hello.']}, f"block wrong: {p.block!r}")
        check(1, p.index is None, f"index should be None, got {p.index!r}")
        check(1, p.fields is None, f"fields should be None, got {p.fields!r}")
    except Exception as e:
        failures.append(f"  Case 1: PatchNotesAction construction raised: {e}")

    # Case 2: nullable optional fields accept None explicitly
    try:
        p = PatchNotesAction(key='k', op='delete_block', block=None, index=2, fields=None)
        check(2, p.block is None, f"block should be None, got {p.block!r}")
        check(2, p.index == 2, f"index wrong: {p.index!r}")
        check(2, p.fields is None, f"fields should be None, got {p.fields!r}")
    except Exception as e:
        failures.append(f"  Case 2: PatchNotesAction null fields raised: {e}")

    # Case 3: round-trip through JSON
    try:
        p = PatchNotesAction(
            key='todo/list', op='replace_block',
            block={'para': ['Updated.']}, index=3, fields=None,
        )
        raw = p.model_dump_json()
        data = json.loads(raw)
        restored = PatchNotesAction.model_validate(data)
        check(3, restored.key == 'todo/list', f"key wrong after round-trip: {restored.key!r}")
        check(3, restored.op == 'replace_block', f"op wrong: {restored.op!r}")
        check(3, restored.block == {'para': ['Updated.']}, f"block wrong: {restored.block!r}")
        check(3, restored.index == 3, f"index wrong: {restored.index!r}")
        check(3, restored.fields is None, f"fields wrong: {restored.fields!r}")
    except Exception as e:
        failures.append(f"  Case 3: PatchNotesAction round-trip raised: {e}")

    # Case 4: extra fields rejected (strict/forbid mode)
    try:
        from pydantic import ValidationError
        raised = False
        try:
            PatchNotesAction(key='k', op='append_block', block=None, index=None, fields=None, extra_junk='bad')
        except ValidationError:
            raised = True
        check(4, raised, "expected ValidationError for extra field, none raised")
    except Exception as e:
        failures.append(f"  Case 4: extra fields test raised unexpectedly: {e}")

    # Case 5: patch_notes appears in EnvoyResponse JSON schema required array
    try:
        import pydantic
        schema = EnvoyResponse.model_json_schema()
        required = schema.get('required', [])
        check(5, 'patch_notes' in required,
              f"'patch_notes' not in EnvoyResponse.required; required={required}")
        # Also verify block/index/fields are in PatchNotesAction required (for OpenAI strict mode)
        defs = schema.get('$defs', {})
        pna = defs.get('PatchNotesAction', {})
        pna_required = pna.get('required', [])
        for field in ('key', 'op', 'block', 'index', 'fields'):
            check(5, field in pna_required,
                  f"'{field}' not in PatchNotesAction required; required={pna_required}")
    except Exception as e:
        failures.append(f"  Case 5: schema required check raised: {e}")


# ══ dispatch_immediate_actions tests ══════════════════════════════════════════

if SCHEMA_AVAILABLE and ORCH_AVAILABLE:

    # Case 6: append_block — correct args forwarded to patch_doc
    try:
        p = PatchNotesAction(key='my/note', op='append_block',
                             block={'para': ['New item.']}, index=None, fields=None)
        resp = _make_response(patch_notes=[p])
        gather = []
        with patch('orchestrator.notes_client.patch_doc', return_value={'status': 'ok'}) as mock_patch:
            dispatch_immediate_actions(MagicMock(), resp, gather, sent_to_addresses=set())
        mock_patch.assert_called_once_with(
            'my/note', 'append_block',
            block={'para': ['New item.']}, index=None, fields=None,
        )
        check(6, any('OK' in r for r in gather), f"expected OK in gather, got {gather}")
    except Exception as e:
        failures.append(f"  Case 6: append_block dispatch raised: {e}")

    # Case 7: replace_block — index passed correctly
    try:
        p = PatchNotesAction(key='todo', op='replace_block',
                             block={'para': ['Done.']}, index=1, fields=None)
        resp = _make_response(patch_notes=[p])
        gather = []
        with patch('orchestrator.notes_client.patch_doc', return_value={'status': 'ok'}) as mock_patch:
            dispatch_immediate_actions(MagicMock(), resp, gather, sent_to_addresses=set())
        mock_patch.assert_called_once_with(
            'todo', 'replace_block',
            block={'para': ['Done.']}, index=1, fields=None,
        )
        check(7, any('OK' in r for r in gather), f"expected OK in gather, got {gather}")
    except Exception as e:
        failures.append(f"  Case 7: replace_block dispatch raised: {e}")

    # Case 8: patch_meta — fields passed, block/index None
    try:
        p = PatchNotesAction(key='my/doc', op='patch_meta',
                             block=None, index=None,
                             fields={'version': 5, 'updated': '2026-03-24'})
        resp = _make_response(patch_notes=[p])
        gather = []
        with patch('orchestrator.notes_client.patch_doc', return_value={'status': 'ok'}) as mock_patch:
            dispatch_immediate_actions(MagicMock(), resp, gather, sent_to_addresses=set())
        mock_patch.assert_called_once_with(
            'my/doc', 'patch_meta',
            block=None, index=None, fields={'version': 5, 'updated': '2026-03-24'},
        )
        check(8, any('OK' in r for r in gather), f"expected OK in gather, got {gather}")
    except Exception as e:
        failures.append(f"  Case 8: patch_meta dispatch raised: {e}")

    # Case 9: delete_block — index passed, block/fields None
    try:
        p = PatchNotesAction(key='notes/scratch', op='delete_block',
                             block=None, index=0, fields=None)
        resp = _make_response(patch_notes=[p])
        gather = []
        with patch('orchestrator.notes_client.patch_doc', return_value={'status': 'ok'}) as mock_patch:
            dispatch_immediate_actions(MagicMock(), resp, gather, sent_to_addresses=set())
        mock_patch.assert_called_once_with(
            'notes/scratch', 'delete_block',
            block=None, index=0, fields=None,
        )
        check(9, any('OK' in r for r in gather), f"expected OK in gather, got {gather}")
    except Exception as e:
        failures.append(f"  Case 9: delete_block dispatch raised: {e}")

    # Case 10: patch_doc returns error dict — recorded as FAILED in gather_results
    try:
        p = PatchNotesAction(key='bad/note', op='append_block',
                             block={'para': ['x']}, index=None, fields=None)
        resp = _make_response(patch_notes=[p])
        gather = []
        with patch('orchestrator.notes_client.patch_doc',
                   return_value={'error': 'key not found: bad/note', 'status_code': 404}):
            dispatch_immediate_actions(MagicMock(), resp, gather, sent_to_addresses=set())
        check(10, any('FAILED' in r for r in gather), f"expected FAILED in gather, got {gather}")
        check(10, any('bad/note' in r for r in gather), f"expected key in gather, got {gather}")
    except Exception as e:
        failures.append(f"  Case 10: patch_doc error response raised: {e}")

    # Case 11: patch_doc raises exception — recorded as FAILED
    try:
        p = PatchNotesAction(key='exploding/note', op='append_block',
                             block={'para': ['x']}, index=None, fields=None)
        resp = _make_response(patch_notes=[p])
        gather = []
        with patch('orchestrator.notes_client.patch_doc', side_effect=ConnectionError('refused')):
            dispatch_immediate_actions(MagicMock(), resp, gather, sent_to_addresses=set())
        check(11, any('FAILED' in r for r in gather), f"expected FAILED in gather, got {gather}")
    except Exception as e:
        failures.append(f"  Case 11: patch_doc exception handling raised: {e}")

    # Case 12: multiple patches — all dispatched in order
    try:
        patches = [
            PatchNotesAction(key='n1', op='append_block', block={'para': ['A']}, index=None, fields=None),
            PatchNotesAction(key='n2', op='delete_block', block=None, index=0, fields=None),
            PatchNotesAction(key='n3', op='patch_meta', block=None, index=None,
                             fields={'updated': '2026-03-24'}),
        ]
        resp = _make_response(patch_notes=patches)
        gather = []
        with patch('orchestrator.notes_client.patch_doc', return_value={'status': 'ok'}) as mock_patch:
            dispatch_immediate_actions(MagicMock(), resp, gather, sent_to_addresses=set())
        check(12, mock_patch.call_count == 3, f"expected 3 patch_doc calls, got {mock_patch.call_count}")
        keys_called = [c.args[0] for c in mock_patch.call_args_list]
        check(12, keys_called == ['n1', 'n2', 'n3'], f"call order wrong: {keys_called}")
        ok_count = sum(1 for r in gather if 'OK' in r)
        check(12, ok_count == 3, f"expected 3 OK results, got {ok_count}: {gather}")
    except Exception as e:
        failures.append(f"  Case 12: multiple patches raised: {e}")

    # Case 13: empty patch_notes — patch_doc never called
    try:
        resp = _make_response(patch_notes=[])
        gather = []
        with patch('orchestrator.notes_client.patch_doc') as mock_patch:
            dispatch_immediate_actions(MagicMock(), resp, gather, sent_to_addresses=set())
        check(13, mock_patch.call_count == 0,
              f"patch_doc should not be called for empty list, called {mock_patch.call_count} time(s)")
    except Exception as e:
        failures.append(f"  Case 13: empty patch_notes raised: {e}")


# ── Report ─────────────────────────────────────────────────────────────────────
print()
if failures:
    print(f"FAIL — {len(failures)} failure(s):")
    for f in failures:
        print(f)
    sys.exit(1)
else:
    print("PASS — all cases passed")
