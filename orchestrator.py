#!/usr/bin/env python3
"""
Envoy Orchestrator - Main processing loop

Fetches emails, calls LLM with structured output, executes actions.
Single-pass processing (no iteration yet).
"""

import sys
import os
import fcntl
import json
import email
import imaplib
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import formatdate, make_msgid, parseaddr
from typing import List, Dict, Any, Optional
import subprocess
import logging
import re
import base64
import smtplib
import netrc
import requests
from datetime import datetime, timezone


# Logging setup
logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] %(levelname)s %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
logger = logging.getLogger("envoy.orchestrator")

# Add gdata-server to path for notes_client import
sys.path.insert(0, os.environ.get('ENVOY_GDATA_DIR', '/home/john/py/gdata-server'))
import notes_client

from maildir_client import MaildirClient as IMAPClient
from envoy_schema import (
    EnvoyResponse, EmailFetch, AttachmentFetch, PatchNotesAction,
    NON_TERMINAL_PHASES, TERMINAL_PHASES, WAITING_PHASE,
)
from list_email_attachments import filter_text
from webdav_deliver import WebDAVDelivery
from uucp_addr import uucp_target, ENVOY_UUCP_FROM, TRUSTED_FOLDER, is_envoy
import mail_refs
import jex_action

# IDs named by "ref:" in the mail being processed: only these may be moved into
# the trusted folder.
REFERENCED_IDS: set = set()
import openai


# Configuration
IMAP_HOST = 'mail.critchley.biz'
START_NOTE = 'envoy/start'  # Initial context note, always loaded
EMAIL_BODY_WARN_CHARS = 4000  # Log a warning if outbound email body exceeds this length
ENVOY_ANALYSED_FLAG = '$EnvoyAnalysed'


SENDMAIL = '/usr/sbin/sendmail'
SMTP_HOST = 'smtp-relay.brevo.com'
SMTP_PORT = 587
SMTP_NETRC_HOST = 'smtp-relay.brevo.com'

# Local addresses delivered via pomelo's Postfix (localhost:25).
# Loaded from mail_routing.json alongside this file.
# ZoneEdit MX routes @critchley.biz onward: john@ → Bluewin, * → Hotmail/Live.
_routing_path = os.path.join(os.path.dirname(__file__), 'mail_routing.json')
with open(_routing_path) as _f:
    LOCAL_SMTP_ADDRESSES: dict = json.load(_f)['local_smtp']

# Addresses that should bypass local SMTP even if present in local_smtp routing.
# This helps loop-test reliability by avoiding local forwarder-specific spam scoring.
_force_brevo_env = os.getenv('ENVOY_FORCE_BREVO_FOR', 'envoy_test@critchley.biz')
FORCE_BREVO_ADDRESSES = {
    a.strip().lower() for a in _force_brevo_env.split(',') if a.strip()
}


def _build_message(to: str, subject: str, body: str,
                   from_addr: str, in_reply_to: str,
                   references: Optional[str] = None,
                   attachments: Optional[List[Dict[str, str]]] = None) -> EmailMessage:
    """Build an EmailMessage. Each attachment dict must have 'filename' and 'content' (str)."""
    msg = EmailMessage()
    msg['From'] = from_addr
    msg['To'] = to
    msg['Subject'] = subject
    msg['Date'] = formatdate(localtime=True)
    msg['Message-ID'] = make_msgid(domain='critchley.biz')
    if in_reply_to:
        msg['In-Reply-To'] = in_reply_to
    if references:
        msg['References'] = references
    msg.set_content(body)
    for att in (attachments or []):
        ct = att.get('content_type', 'text/plain')
        if '/' in ct:
            maintype, subtype = ct.split('/', 1)
        else:
            maintype, subtype = 'text', 'plain'
        if maintype not in ('text',) and ct != 'application/json':
            logger.warning(
                f"  Attachment '{att['filename']}': unsupported content type '{ct}', "
                "sending as text/plain"
            )
            maintype, subtype = 'text', 'plain'
        msg.add_attachment(
            att['content'].encode('utf-8'),
            maintype=maintype,
            subtype=subtype,
            filename=att['filename'],
        )
    return msg


def deliver_via_local_smtp(to: str, subject: str, body: str,
                            from_addr: str = 'Envoy <envoy@critchley.biz>',
                            in_reply_to: str = None,
                            references: str = None,
                            attachments: Optional[List[Dict[str, str]]] = None) -> bytes:
    """Deliver an email through pomelo's Postfix. Returns raw message bytes."""
    msg = _build_message(to, subject, body, from_addr, in_reply_to, references, attachments)
    raw = msg.as_bytes()
    logger.info(f"Sending email via sendmail to {to}")
    logger.info(f"  Outbound Message-ID: {msg['Message-ID']}")
    preview = body[:300].replace('\n', ' ')
    logger.info(f"  Body preview ({len(body)} chars): {preview!r}")
    subprocess.run([SENDMAIL, '-oi', '-t', '-f', 'envoy@pomelo'], input=raw, check=True, timeout=30)
    return raw


def deliver_via_brevo(to: str, subject: str, body: str,
                      from_addr: str = 'Envoy <envoy@critchley.biz>',
                      in_reply_to: str = None,
                      references: str = None,
                      attachments: Optional[List[Dict[str, str]]] = None) -> bytes:
    """Deliver an email via Brevo SMTP relay. Returns raw message bytes."""
    msg = _build_message(to, subject, body, from_addr, in_reply_to, references, attachments)
    raw = msg.as_bytes()
    logger.info(f"Sending email via Brevo SMTP to {to}")
    logger.info(f"  Outbound Message-ID: {msg['Message-ID']}")
    preview = body[:300].replace('\n', ' ')
    logger.info(f"  Body preview ({len(body)} chars): {preview!r}")
    auth = netrc.netrc().authenticators(SMTP_NETRC_HOST)
    smtp_user, smtp_password = auth[0], auth[2]
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=30) as smtp:
        smtp.ehlo()
        smtp.starttls()
        smtp.ehlo()
        smtp.login(smtp_user, smtp_password)
        smtp.send_message(msg)
    return raw


# Keep deliver_via_mail as an alias for Brevo (used by any remaining callers).
deliver_via_mail = deliver_via_brevo


def deliver_via_uucp(to: str, subject: str, body: str,
                     from_addr: str = ENVOY_UUCP_FROM, **kwargs) -> bytes:
    """Mail to one of our own hosts: local Postfix routes it over UUCP.

    The From is pomelo's envoy mailbox so that an answer comes back the same way.
    """
    if parseaddr(from_addr)[1] == 'envoy@critchley.biz':
        from_addr = ENVOY_UUCP_FROM
    return deliver_via_local_smtp(to, subject, body, from_addr, **kwargs)


def resolve_delivery(raw: str):
    """
    Clean a raw email address and resolve the delivery function and target.

    Internal addresses (john, envoy) go via local Postfix.
    Everything else goes via Brevo.
    Returns (deliver_fn, target_address).
    """
    _, addr = parseaddr(raw)
    if not addr:
        addr = raw.strip()
    addr = addr.lower()
    internal = uucp_target(addr)
    if internal:
        return deliver_via_uucp, internal
    raise ValueError(f"Envoy can only mail our own hosts, not {addr!r}")


def map_email_address(raw: str) -> str:
    """Return the resolved delivery address for a raw header value."""
    _, target = resolve_delivery(raw)
    return target


def parse_email_message(raw_bytes: bytes) -> Dict[str, Any]:
    """
    Parse raw email bytes into structured data.

    Args:
        raw_bytes: Raw email message bytes from IMAP

    Returns:
        Dictionary with parsed email fields.
        If a JSON attachment with "type": "continuation" is found,
        the parsed dict will include 'continuation': <dict>.
    """
    msg = BytesParser(policy=policy.default).parsebytes(raw_bytes)
    # Extract text body, JSON continuation, and attachment metadata/content
    body = ""
    continuation = None
    attachments = []      # [{filename, content_type, size}, ...]  — metadata only
    attachment_raw = []   # [{filename, content_type, raw: bytes|None}]  — lazy; None for binary

    if msg.is_multipart():
        for part in msg.walk():
            content_type = part.get_content_type()
            cdisp = part.get_content_disposition()
            if content_type == 'text/plain' and not body and cdisp != 'attachment':
                body = part.get_content()
            elif cdisp == 'attachment':
                raw_payload = part.get_payload(decode=True) or b''
                fname = part.get_filename() or '(no filename)'
                # Check if this is a continuation JSON before adding to attachments
                if content_type == 'application/json':
                    try:
                        data = json.loads(raw_payload.decode('utf-8'))
                        if isinstance(data, dict) and data.get('type') == 'continuation':
                            continuation = data
                            continue  # Don't expose continuation.json as an attachment
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        pass
                size = len(raw_payload)
                attachments.append({'filename': fname, 'content_type': content_type, 'size': size})
                # Store raw bytes only for text-decodable types; None for binary (avoids retaining large blobs)
                is_text = content_type.startswith('text/') or content_type == 'application/json'
                attachment_raw.append({'filename': fname, 'content_type': content_type, 'raw': raw_payload if is_text else None})
    else:
        body = msg.get_content()

    parsed = {
        'message_id': msg.get('Message-ID', ''),
        'from': msg.get('From', ''),
        'to': msg.get('To', ''),
        'subject': msg.get('Subject', ''),
        'date': msg.get('Date', ''),
        'in_reply_to': msg.get('In-Reply-To', ''),
        'references': msg.get('References', ''),
        'body': body
    }
    if attachments:
        parsed['attachments'] = attachments
        parsed['_attachment_raw'] = attachment_raw  # positional list; index N-1 = listing [N]
    if continuation:
        parsed['continuation'] = continuation
        logger.info(f"Parsed continuation email: {parsed['subject']} (iteration {continuation.get('iteration', '?')}, total {continuation.get('total_iterations', '?')})")
    else:
        att_info = f", {len(attachments)} attachment(s)" if attachments else ""
        logger.info(f"Parsed email: {parsed['subject']} from {parsed['from']} (Message-ID: {parsed['message_id']}{att_info})")
    return parsed


def fetch_unread_emails(client: IMAPClient, folder: str = 'INBOX', search_criteria: str = 'UNSEEN') -> List[Dict[str, Any]]:
    """
    Fetch emails from specified folder matching search criteria.

    Args:
        client: IMAP client connection
        folder: IMAP folder to search (default: INBOX)
        search_criteria: IMAP search criteria (default: UNSEEN)

    Returns:
        List of parsed email dictionaries
    """
    emails = []

    client.select_folder(folder)
    logger.info(f"Selected folder: {folder}")
    message_ids = client.search(search_criteria)
    logger.info(f"Found {len(message_ids)} message(s) matching '{search_criteria}'")
    for msg_id in message_ids:
        logger.info(f"Fetching message ID: {msg_id}")
        raw_data = client.fetch(msg_id)
        parsed = parse_email_message(raw_data)
        parsed['imap_id'] = msg_id
        emails.append(parsed)
    logger.info(f"Total emails fetched: {len(emails)}")
    return emails


def fetch_emails_by_imap_ids(client: IMAPClient, folder: str, message_ids: List[bytes]) -> List[Dict[str, Any]]:
    """Fetch full RFC822 messages by IMAP sequence IDs from a selected folder."""
    emails = []
    client.select_folder(folder)
    for msg_id in message_ids:
        try:
            raw_data = client.fetch(msg_id)
            parsed = parse_email_message(raw_data)
            parsed['imap_id'] = msg_id
            parsed['imap_folder'] = folder
            emails.append(parsed)
        except Exception as e:
            logger.warning(f"Failed to fetch IMAP message {msg_id} from {folder}: {e}")
    return emails


def _normalize_subject_for_grouping(subject: str) -> str:
    """Normalize a subject line into a stable grouping key."""
    if not subject:
        return '(no-subject)'
    s = subject.strip()
    while True:
        lower = s.lower()
        if lower.startswith('re:') or lower.startswith('fwd:') or lower.startswith('fw:'):
            s = s.split(':', 1)[1].strip()
            continue
        break
    return re.sub(r'\s+', ' ', s).lower() or '(no-subject)'


def scan_inbox_headers_for_drain(client: IMAPClient, folder: str = 'INBOX') -> List[Dict[str, Any]]:
    """
    Scan UNSEEN emails via headers only and build semantic-ish groups.

    This is a conservative first pass for inbox drain: it groups by normalized
    subject, marks scanned messages with $EnvoyAnalysed, and returns groups for
    deterministic processing order.
    """
    client.select_folder(folder)
    try:
        imap_ids = client.search(f'UNSEEN UNKEYWORD {ENVOY_ANALYSED_FLAG}')
    except Exception:
        # Some servers may not support UNKEYWORD; fall back to UNSEEN.
        imap_ids = client.search('UNSEEN')
    if not imap_ids:
        return []

    headers = []
    for imap_id in imap_ids:
        parsed = _fetch_headers_only(client, imap_id, folder)
        if not parsed:
            continue
        parsed['group_key'] = _normalize_subject_for_grouping(parsed.get('subject', ''))
        headers.append(parsed)
        try:
            client.set_flags(imap_id, [ENVOY_ANALYSED_FLAG])
        except Exception as e:
            logger.warning(f"Failed to set {ENVOY_ANALYSED_FLAG} on {imap_id}: {e}")

    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for h in headers:
        grouped.setdefault(h['group_key'], []).append(h)

    groups = []
    for key in sorted(grouped.keys()):
        items = sorted(grouped[key], key=lambda x: x.get('date', ''))
        groups.append({'group_key': key, 'emails': items})
    return groups


def write_drain_session_note(groups: List[Dict[str, Any]]) -> str:
    """Write a drain session snapshot note and return its key."""
    ts = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    note_key = f'envoy/drain/{ts}'

    content = [
        {'heading': {'level': 1, 'text': 'Envoy Inbox Drain Session'}},
        {'para': [f"Generated: {ts}"]},
        {'para': [f"Groups: {len(groups)}"]},
    ]

    for idx, group in enumerate(groups, 1):
        content.append({'heading': {'level': 2, 'text': f"Group {idx}: {group['group_key']}"}})
        for em in group['emails']:
            content.append({
                'para': [
                    f"Message-ID: {em.get('message_id', '')} | ",
                    f"From: {em.get('from', '')} | ",
                    f"Subject: {em.get('subject', '')} | ",
                    f"Date: {em.get('date', '')}",
                ]
            })

    note = {
        'title': 'Envoy Inbox Drain Session',
        'version': 1,
        'updated': datetime.now(timezone.utc).strftime('%Y-%m-%d'),
        'content': content,
    }

    result = notes_client.write_doc(note_key, note)
    if isinstance(result, str) and result.startswith('Error'):
        raise RuntimeError(result)
    logger.info(f"Wrote drain session note: {note_key}")
    return note_key


def order_emails_by_drain_groups(
    emails: List[Dict[str, Any]],
    groups: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Order fetched full emails according to scan group order, continuations first."""
    by_mid = {e.get('message_id', ''): e for e in emails}
    ordered: List[Dict[str, Any]] = []
    seen = set()

    # Group 0 behavior: continuation emails first.
    continuations = [e for e in emails if e.get('continuation')]
    for e in continuations:
        mid = e.get('message_id', '')
        if mid not in seen:
            ordered.append(e)
            seen.add(mid)

    # Then follow scan group order.
    for group in groups:
        for hdr in group.get('emails', []):
            mid = hdr.get('message_id', '')
            em = by_mid.get(mid)
            if em and mid not in seen:
                ordered.append(em)
                seen.add(mid)

    # Any remainder (e.g. malformed/missing headers) in original order.
    for e in emails:
        mid = e.get('message_id', '')
        if mid not in seen:
            ordered.append(e)
            seen.add(mid)

    return ordered


def load_start_note() -> Dict[str, Any]:
    """
    Load the start note that provides initial context.

    Returns:
        Start note document
    """
    logger.info(f"Loading start note: {START_NOTE}")
    doc = notes_client.read_doc(START_NOTE)
    if isinstance(doc, str):  # Error message
        logger.error(f"Failed to load start note '{START_NOTE}': {doc}")
        raise RuntimeError(f"Failed to load start note '{START_NOTE}': {doc}")
    logger.info(f"Loaded start note: {doc.get('title', '<no title>')}")
    return doc


def load_contents_note() -> Dict[str, Any]:
    """
    Load the CONTENTS note that provides an index of all available notes.

    Returns:
        CONTENTS note document
    """
    logger.info("Loading CONTENTS note")
    doc = notes_client.read_doc('CONTENTS')
    if isinstance(doc, str):  # Error message
        logger.warning(f"Failed to load CONTENTS note: {doc}")
        return None
    logger.info("Loaded CONTENTS note")
    return doc


def load_start_notes(note_keys: List[str]) -> List[Dict[str, Any]]:
    """
    Load multiple start notes for context.

    Args:
        note_keys: List of note keys to load

    Returns:
        List of loaded note documents with their keys
    """
    notes = []
    for key in note_keys:
        logger.info(f"Loading start note: {key}")
        doc = notes_client.read_doc(key)
        if isinstance(doc, str):  # Error message
            logger.error(f"Failed to load start note '{key}': {doc}")
            raise RuntimeError(f"Failed to load start note '{key}': {doc}")
        logger.info(f"Loaded start note: {doc.get('title', '<no title>')}")
        notes.append({'key': key, 'doc': doc})
    return notes


BOOTSTRAP_NOTE_KEYS = ['', 'README']


def canonical_start_note_keys(note_keys: Optional[List[str]] = None) -> List[str]:
    """Return canonical notes bootstrap order followed by agent context.

    The notes store defines the empty root note followed by README as the
    mandatory discovery path.  Callers may add task/agent-specific notes, but
    cannot accidentally omit or reorder those bootstrap documents.
    """
    requested = note_keys if note_keys is not None else ['envoy/start']
    ordered = BOOTSTRAP_NOTE_KEYS + requested
    return list(dict.fromkeys(ordered))


def fetch_notes(note_keys: List[str]) -> List[Dict[str, Any]]:
    """
    Fetch multiple notes from the notes store.

    Args:
        note_keys: List of note keys to fetch

    Returns:
        List of note documents
    """
    notes = []
    for key in note_keys:
        logger.info(f"Fetching note: {key}")
        doc = notes_client.read_doc(key)
        if isinstance(doc, str):  # Error message
            logger.warning(f"Failed to fetch note '{key}': {doc}")
            continue
        notes.append({'key': key, 'doc': doc})
    logger.info(f"Fetched {len(notes)} notes")
    return notes


def list_note_keys() -> List[str]:
    """List every notes-store key, raising a useful error on client failure."""
    keys = notes_client.list_docs()
    if isinstance(keys, str):
        raise RuntimeError(keys)
    if not isinstance(keys, list) or not all(isinstance(key, str) for key in keys):
        raise RuntimeError(f"Unexpected notes key-list response: {type(keys).__name__}")
    return keys


def fetch_emails_by_id(client: IMAPClient, email_fetches: List['EmailFetch'], folder_list: List[str]) -> List[Dict[str, Any]]:
    """
    Fetch emails by Message-ID with per-ID folder hints.

    Each EmailFetch has a message_id and a folder hint. The hinted folder
    is searched first, then the default order: INBOX, Done, then remaining
    folders from folder_list.

    Args:
        client: IMAP client connection
        email_fetches: List of EmailFetch objects (message_id + folder hint)
        folder_list: All known IMAP folders (for fallback search)

    Returns:
        List of parsed email dictionaries (with imap_folder set)
    """
    emails = []
    default_order = [TRUSTED_FOLDER, 'INBOX', 'Done', 'Sent']
    default_order += [f for f in folder_list if f not in default_order]

    for ef in email_fetches:
        logger.info(f"Searching for Message-ID: {ef.message_id} (hint: {ef.folder or 'none'})")
        search_order = [ef.folder] if ef.folder else []
        search_order.extend(f for f in default_order if f not in search_order)

        found = False
        for folder in search_order:
            client.select_folder(folder)
            imap_ids = client.search(f'HEADER Message-ID "{ef.message_id}"')
            if imap_ids:
                raw_data = client.fetch(imap_ids[0])
                parsed = parse_email_message(raw_data)
                parsed['imap_id'] = imap_ids[0]
                parsed['imap_folder'] = folder
                emails.append(parsed)
                found = True
                break
        if not found:
            logger.warning(f"Email {ef.message_id} not found in any folder")
    logger.info(f"Fetched {len(emails)} emails by ID")
    return emails


_HEADER_FIELDS = 'DATE SUBJECT FROM TO CC MESSAGE-ID IN-REPLY-TO REFERENCES'

_MID_PATTERN = re.compile(r'<[^>@\s]+@[^>\s]+>')


def _parse_email_date(date_str: str):
    """Parse email Date header for sorting. Returns epoch on failure."""
    from email.utils import parsedate_to_datetime
    import datetime
    try:
        return parsedate_to_datetime(date_str or '')
    except Exception:
        return datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)


class EmailCache:
    """In-memory cache of email headers/bodies, keyed by normalised Message-ID."""

    def __init__(self):
        self._store: Dict[str, Dict[str, Any]] = {}

    @staticmethod
    def _key(message_id: str) -> str:
        mid = message_id.strip()
        if mid.startswith('<') and mid.endswith('>'):
            mid = mid[1:-1]
        return mid

    def get(self, message_id: str) -> Optional[Dict[str, Any]]:
        return self._store.get(self._key(message_id))

    def put(self, entry: Dict[str, Any]):
        k = self._key(entry.get('message_id', ''))
        if k:
            self._store[k] = entry

    def remove(self, message_id: str):
        self._store.pop(self._key(message_id), None)

    def update_folder(self, message_id: str, folder: str):
        entry = self.get(message_id)
        if entry:
            entry['imap_folder'] = folder

    def __contains__(self, message_id: str) -> bool:
        return self._key(message_id) in self._store

    def __len__(self) -> int:
        return len(self._store)


def _fetch_headers_only(client: IMAPClient, imap_id: bytes, folder: str) -> Dict[str, Any]:
    """Fetch headers-only for a specific IMAP message. Returns dict with body=None."""
    status, data = client.connection.fetch(
        imap_id, f'(FLAGS BODY.PEEK[HEADER.FIELDS ({_HEADER_FIELDS})])'
    )
    if status != 'OK' or not data:
        return {}
    # IMAP responses may contain multiple items; find the (metadata, header_bytes) tuple.
    response_tuple = None
    for item in data:
        if isinstance(item, tuple) and len(item) == 2 and isinstance(item[1], bytes):
            response_tuple = item
            break
    if not response_tuple:
        return {}
    flags_str = response_tuple[0].decode('utf-8', errors='replace')
    header_bytes = response_tuple[1]
    parsed = parse_email_headers(header_bytes, flags_str, folder)
    parsed['imap_id'] = imap_id
    parsed['imap_folder'] = parsed.pop('folder', folder)
    parsed['body'] = None
    return parsed


def fetch_thread_chain(
    client: IMAPClient,
    trigger: Dict[str, Any],
    cache: EmailCache,
    folder_list: List[str],
    bundle_note_doc: Optional[Dict[str, Any]] = None,
    max_ancestors: int = 15,
):
    """Build the email thread chain for the trigger.

    Returns (pool, not_available) where:
      pool           — list with trigger as [0], ancestors sorted newest-first as [1:]
      not_available  — set of Message-ID strings not found in any IMAP folder

    The trigger (#1) always has a full body. In-Reply-To (direct parent) is
    upgraded to full body automatically. Older ancestors are headers-only;
    the LLM can request full bodies via add_emails with the Quick-ID.
    """
    def _mid(s):
        s = s.strip()
        if s.startswith('<') and s.endswith('>'):
            s = s[1:-1]
        return s

    trigger_mid = _mid(trigger.get('message_id', ''))
    cache.put(trigger)

    # Remember which folder was selected before we start searching across all folders,
    # so we can restore it afterwards (IMAP SELECT side-effects the session state).
    _folder_before = client.current_folder

    candidate_mids = []
    seen = {trigger_mid}

    # References header: full ancestor chain (space-separated Message-IDs)
    refs_raw = trigger.get('references', '')
    if refs_raw:
        for m in _MID_PATTERN.findall(refs_raw):
            mid = _mid(m)
            if mid and mid not in seen:
                candidate_mids.append(mid)
                seen.add(mid)
        candidate_mids = candidate_mids[:max_ancestors]

    # Always include In-Reply-To if not already covered by References.
    # This handles the case where a mailer sets In-Reply-To to a MID that was
    # omitted from References (malformed email), ensuring the direct parent is
    # still searched and, if absent, appears in not_available.
    irt = _mid(trigger.get('in_reply_to', ''))
    if irt and irt not in seen:
        candidate_mids.append(irt)
        seen.add(irt)

    # Scan bundle note text for additional Message-IDs (continuation runs only).
    # Cap to avoid IMAP search explosion from large bundle notes.
    _MAX_BUNDLE_IDS = 10
    if bundle_note_doc:
        bundle_text = json.dumps(bundle_note_doc)
        for m in _MID_PATTERN.findall(bundle_text):
            if len(candidate_mids) >= max_ancestors + _MAX_BUNDLE_IDS:
                break
            mid = _mid(m)
            if mid and mid not in seen:
                candidate_mids.append(mid)
                seen.add(mid)

    search_order = [TRUSTED_FOLDER, 'INBOX', 'Done', 'Sent']
    search_order += [f for f in folder_list if f not in search_order]
    not_available = set()
    for mid in candidate_mids:
        if mid in cache:
            continue
        found = False
        for folder in search_order:
            try:
                client.select_folder(folder)
                imap_ids = client.search(f'HEADER Message-ID "<{mid}>"')
                if not imap_ids:
                    imap_ids = client.search(f'HEADER Message-ID "{mid}"')
                if imap_ids:
                    entry = _fetch_headers_only(client, imap_ids[0], folder)
                    if entry:
                        cache.put(entry)
                    found = True
                    break
            except Exception as e:
                logger.debug(f"  Thread: search in '{folder}' for <{mid}> failed: {e}")
        if not found:
            not_available.add(mid)
            logger.info(f"  Thread: <{mid}> not found in any folder")

    # Upgrade the In-Reply-To direct parent to full body.
    # All other ancestors remain headers-only; the LLM can request full bodies
    # via add_emails if needed. Envoy's own sent replies are findable via the
    # Sent folder (the References chain on outgoing emails ensures this).
    irt_mid = _mid(trigger.get('in_reply_to', ''))
    if irt_mid and irt_mid in cache:
        entry = cache.get(irt_mid)
        if entry.get('body') is None:
            imap_id = entry.get('imap_id')
            folder = entry.get('imap_folder', 'INBOX')
            if imap_id:
                try:
                    client.select_folder(folder)
                    raw = client.fetch(imap_id)
                    full = parse_email_message(raw)
                    full['imap_id'] = imap_id
                    full['imap_folder'] = folder
                    cache.put(full)
                    logger.info(f"  Thread: upgraded In-Reply-To <{irt_mid}> to full body")
                except Exception as e:
                    logger.warning(f"  Thread: failed to upgrade In-Reply-To <{irt_mid}>: {e}")

    # Build pool: trigger + ancestors in newest-first order.
    # candidate_mids is in References order (oldest first), so reverse it.
    # Fall back to date sort only for bundle-note extras not in References order.
    refs_mids_set = set(candidate_mids[:max_ancestors])
    refs_ancestors = []
    extra_ancestors = []
    for mid in reversed(candidate_mids):
        if mid in not_available:
            continue
        entry = cache.get(mid)
        if not entry:
            continue
        if mid in refs_mids_set:
            refs_ancestors.append(entry)
        else:
            extra_ancestors.append(entry)
    extra_ancestors.sort(key=lambda e: _parse_email_date(e.get('date', '')), reverse=True)
    ancestors = refs_ancestors + extra_ancestors

    pool = [cache.get(trigger_mid) or trigger] + ancestors
    logger.info(f"  Thread chain: {len(pool)} email(s), {len(not_available)} not available")

    # Restore the IMAP folder that was selected before we began searching across folders.
    if _folder_before:
        try:
            client.select_folder(_folder_before)
        except Exception as e:
            logger.warning(f"  Thread: could not restore selected folder '{_folder_before}': {e}")

    return pool, not_available


def _decode_header_value(raw: str) -> str:
    """Decode a MIME-encoded header value (e.g. =?utf-8?b?...?=) to plain text."""
    try:
        return str(email.header.make_header(email.header.decode_header(raw)))
    except Exception:
        return raw


def parse_email_headers(raw_header_bytes: bytes, flags_str: str, folder: str) -> Dict[str, Any]:
    """
    Parse header-only bytes from an IMAP BODY.PEEK[HEADER.FIELDS ...] fetch.

    Returns a dict with header fields, read/starred status, and folder.
    No body content is included.
    """
    result: Dict[str, Any] = {
        'date': '', 'subject': '', 'from': '', 'to': '', 'cc': '',
        'message_id': '', 'in_reply_to': '', 'references': '',
        'read': False, 'starred': False, 'folder': folder,
    }
    for line in raw_header_bytes.decode('utf-8', errors='replace').splitlines():
        lower = line.lower()
        if lower.startswith('date:'):
            result['date'] = line[5:].strip()
        elif lower.startswith('subject:'):
            result['subject'] = _decode_header_value(line[8:].strip())
        elif lower.startswith('from:'):
            result['from'] = _decode_header_value(line[5:].strip())
        elif lower.startswith('to:'):
            result['to'] = _decode_header_value(line[3:].strip())
        elif lower.startswith('cc:'):
            result['cc'] = _decode_header_value(line[3:].strip())
        elif lower.startswith('message-id:'):
            result['message_id'] = line[11:].strip()
        elif lower.startswith('in-reply-to:'):
            result['in_reply_to'] = line[12:].strip()
        elif lower.startswith('references:'):
            result['references'] = line[11:].strip()
    result['read'] = '\\Seen' in flags_str
    result['starred'] = '\\Flagged' in flags_str
    return result


def _imap_quote(value: str) -> str:
    """Escape a value for use inside an IMAP quoted-string (RFC 3501 §4.3).

    Only two characters need escaping: backslash → \\\\ and double-quote → \\".
    Backslash must be escaped first to avoid double-escaping.
    """
    return value.replace('\\', '\\\\').replace('"', '\\"')


def search_emails_imap(client: IMAPClient, search: 'EmailSearch') -> List[Dict[str, Any]]:
    """
    Search for emails using IMAP search criteria.

    Returns header-only results (no body). Use fetch_emails_by_id / add_emails
    to retrieve full message bodies for specific results.

    Args:
        client: IMAP client connection
        search: EmailSearch object with filter criteria

    Returns:
        List of header dicts (date, subject, from, to, cc, message_id,
        in_reply_to, references, read, starred, folder)
    """
    results = []
    folder = search.folder if search.folder else 'INBOX'

    # Build IMAP search criteria
    criteria_parts = []
    if search.sender:
        criteria_parts.append(f'FROM "{_imap_quote(search.sender)}"')
    if search.subject_contains:
        criteria_parts.append(f'SUBJECT "{_imap_quote(search.subject_contains)}"')
    if search.since:
        from datetime import datetime
        date_obj = datetime.fromisoformat(search.since.split('T')[0])
        criteria_parts.append(f'SINCE {date_obj.strftime("%d-%b-%Y")}')
    if search.before:
        from datetime import datetime
        date_obj = datetime.fromisoformat(search.before.split('T')[0])
        criteria_parts.append(f'BEFORE {date_obj.strftime("%d-%b-%Y")}')
    if search.search_flags:
        criteria_parts.extend(search.search_flags.split())

    search_criteria = ' '.join(criteria_parts) if criteria_parts else 'ALL'
    logger.info(f"Searching folder '{folder}' with criteria: {search_criteria}")

    client.select_folder(folder)
    imap_ids = client.search(search_criteria)
    logger.info(f"Found {len(imap_ids)} matching emails in {folder}")

    for imap_id in imap_ids[:20]:
        status, data = client.connection.fetch(
            imap_id, f'(FLAGS BODY.PEEK[HEADER.FIELDS ({_HEADER_FIELDS})])'
        )
        if status != 'OK' or not data or not isinstance(data[0], tuple):
            continue
        flags_str = data[0][0].decode('utf-8', errors='replace')
        header_bytes = data[0][1]
        parsed = parse_email_headers(header_bytes, flags_str, folder)
        results.append(parsed)

    logger.info(f"Returning {len(results)} header results from '{folder}'")
    return results


def call_llm(
    emails: List[Dict[str, Any]],
    start_notes: List[Dict[str, Any]],
    api_key: str,
    iteration: int = 1,
    working_note: str = "",
    gathered_notes: Optional[List[Dict[str, Any]]] = None,
    gathered_emails: Optional[List[Dict[str, Any]]] = None,
    gathered_attachments: Optional[List[Dict[str, Any]]] = None,
    contents_note: Optional[Dict[str, Any]] = None,
    folder_list: Optional[List[str]] = None,
    failed_fetches: Optional[Dict[str, int]] = None,
    gather_results: Optional[List[str]] = None,
    search_results: Optional[List[Dict[str, Any]]] = None,
    attempted_searches: Optional[List[str]] = None,
    model: str = 'gpt-6-luna',
    max_continuous_iterations: Optional[int] = None,
    total_iteration_count: int = 1,
    state_note: Optional[Dict[str, Any]] = None,
    bundle_notes: Optional[List[Dict[str, Any]]] = None,
    current_phase: str = 'triage',
    available_phases_block: str = '',
    thread_not_available: Optional[set] = None,
    note_key_listing: Optional[List[str]] = None,
) -> EnvoyResponse:
    """
    Call OpenAI with structured output using separate messages.

    Args:
        emails: List of parsed email messages
        start_notes: List of start note documents with their keys
        api_key: OpenAI API key
        iteration: Current iteration number
        working_note: Working note from previous iteration
        gathered_notes: Additional notes fetched during iteration
        gathered_emails: Additional emails fetched during iteration
        contents_note: CONTENTS note for note discovery
        folder_list: Available IMAP folders (included in context)
        gather_results: Results from previous iteration's gathering actions
        state_note: Instruction note for the current phase (envoy/states/{phase})
        bundle_notes: Auto-loaded notes from the thread's context bundle
        current_phase: Current processing phase (for prompt labelling)

    Returns:
        Parsed EnvoyResponse
    """
    # Initialize defaults
    if gathered_notes is None:
        gathered_notes = []
    if gathered_emails is None:
        gathered_emails = []
    if gathered_attachments is None:
        gathered_attachments = []
    if attempted_searches is None:
        attempted_searches = []

    # Log context summary before calling LLM
    logger.info("Calling OpenAI LLM...")
    logger.info(f"  Context: {len(start_notes)} start note(s): {[n['key'] for n in start_notes]}")
    logger.info(f"  Context: {len(emails)} original email(s)")
    if gathered_notes:
        logger.info(f"  Context: {len(gathered_notes)} gathered note(s): {[n['key'] for n in gathered_notes]}")
    if gathered_emails:
        logger.info(f"  Context: {len(gathered_emails)} gathered email(s)")
    if working_note:
        logger.info(f"  Context: Working note present ({len(working_note)} chars)")

    client = openai.OpenAI(api_key=api_key)

    # Load the fixed schema (with inlined $refs, strict-mode compatible)
    schema_path = os.path.join(os.path.dirname(__file__), 'new_envoy_response_schema.json')
    with open(schema_path, 'r') as f:
        envoy_schema = jex_action.add_to_schema(json.load(f))

    try:
        # Build messages list with separate objects
        messages = []

        # System message
        messages.append({
            "role": "system",
            "content": (
                "You are Envoy, an email-native AI agent. "
                "Process emails and decide on actions. "
                "Return structured responses using the EnvoyResponse schema. "
                "Each email in context is assigned a Quick-ID (#1, #2, ...) shown in its header. "
                "RECOMMENDED: When specifying move_emails or delete_emails, use the Quick-ID "
                "(e.g. '#1') rather than the full Message-ID. "
                "Quick-IDs are short integers — safe to copy without transcription errors. "
                "Real Message-IDs contain '@' and are long opaque strings that are easily mangled."
            )
        })

        # Canonical notes-store bootstrap must precede the index and any
        # agent/task-specific context.
        bootstrap_notes = [n for n in start_notes if n['key'] in BOOTSTRAP_NOTE_KEYS]
        context_notes = [n for n in start_notes if n['key'] not in BOOTSTRAP_NOTE_KEYS]
        for start_note_data in bootstrap_notes:
            messages.append({
                "role": "user",
                "content": f"〶 Notes bootstrap: {start_note_data['key']!r}\n{json.dumps(start_note_data['doc'], indent=2)}"
            })

        # CONTENTS note for note discovery
        if contents_note:
            messages.append({
                "role": "user",
                "content": f"〶 Notes index (contents)\n{json.dumps(contents_note, indent=2)}"
            })

        if note_key_listing is not None:
            messages.append({
                "role": "user",
                "content": (
                    f"〶 Complete notes key listing ({len(note_key_listing)} keys)\n" +
                    "\n".join(f"  - {key!r}" for key in note_key_listing) +
                    "\nFetch documents with add_notes in manageable batches; use drop when a batch is finished."
                )
            })

        # Agent/task-specific start notes are applied only after discovery.
        for start_note_data in context_notes:
            messages.append({
                "role": "user",
                "content": f"〶 Initial context: {start_note_data['key']}\n{json.dumps(start_note_data['doc'], indent=2)}"
            })

        # Phase instruction note (envoy/states/{phase}) — guidance for current phase
        if state_note:
            messages.append({
                "role": "user",
                "content": f"〶 Phase instructions: {current_phase}\n{json.dumps(state_note, indent=2)}"
            })

        # Bundle notes — auto-loaded context for this thread/topic
        if bundle_notes:
            for bn in bundle_notes:
                messages.append({
                    "role": "user",
                    "content": f"〶 Bundle context: {bn['key']}\n{json.dumps(bn['doc'], indent=2)}"
                })

        # Available IMAP folders
        if folder_list:
            messages.append({
                "role": "user",
                "content": f"〶 Available IMAP folders\n{', '.join(folder_list)}"
            })

        # Iteration info with available phases
        iter_content = (
            f"〶 Iteration {iteration}/{'∞' if max_continuous_iterations is None else max_continuous_iterations} this run "
            f"(total: {total_iteration_count}/{MAX_TOTAL_ITERATIONS})\n"
            f"Current phase: {current_phase}\n"
        )
        if available_phases_block:
            iter_content += available_phases_block + "\n"
        iter_content += (
            "Set 'status' to the next phase from the available list above.\n"
            "Set 'bundle_key' if you have identified or created a context bundle for this thread.\n"
            "When referencing emails in actions (move, delete, add_emails), use Quick-IDs (#1, #2, ...)"
            " rather than full Message-IDs wherever possible."
        )
        messages.append({"role": "user", "content": iter_content})

        # Working note from previous iteration (if any)
        if working_note:
            messages.append({
                "role": "user",
                "content": f"〶 Working note\n{working_note}"
            })

        # Results from previous iteration's gathering actions
        if gather_results:
            messages.append({
                "role": "user",
                "content": "〶 Results from previous iteration\n" + "\n".join(f"  {r}" for r in gather_results)
            })

        # Gathered notes (if any)
        if gathered_notes:
            notes_content = "〶 Gathered notes\n"
            for note_data in gathered_notes:
                notes_content += f"\n〶 Note: {note_data['key']}\n"
                notes_content += json.dumps(note_data['doc'], indent=2) + "\n"
            messages.append({
                "role": "user",
                "content": notes_content
            })

        # Each email in the thread pool as a separate message.
        # Determine which pool entry is the direct In-Reply-To of the trigger (#1).
        _trigger = emails[0] if emails else {}
        _irt_raw = _trigger.get('in_reply_to', '').strip()
        _irt_mid = EmailCache._key(_irt_raw) if _irt_raw else None
        _pool_mids = {EmailCache._key(em.get('message_id', '')): i for i, em in enumerate(emails, 1)}

        for i, email_msg in enumerate(emails, 1):
            if i == 1:
                label = "Email"
            else:
                this_mid = EmailCache._key(email_msg.get('message_id', ''))
                label = "Thread message (direct parent)" if this_mid == _irt_mid else "Thread message"
            email_content = f"〶 {label} #{i}\nFrom: {email_msg['from']}\nTo: {email_msg['to']}"
            if email_msg.get('cc'):
                email_content += f"\nCC: {email_msg['cc']}"
            email_content += (
                f"\nSubject: {email_msg['subject']}"
                f"\nDate: {email_msg['date']}"
                f"\nMessage-ID: {email_msg['message_id']}"
            )
            if email_msg.get('in_reply_to'):
                # If the parent is in the pool, show the Quick-ID so the LLM can reference it
                _parent_mid = EmailCache._key(email_msg.get('in_reply_to', ''))
                _parent_qid = _pool_mids.get(_parent_mid)
                parent_ref = f" (Quick-ID #{_parent_qid})" if _parent_qid else ""
                email_content += f"\nIn-Reply-To: {email_msg['in_reply_to']}{parent_ref}"
            if email_msg.get('references'):
                email_content += f"\nReferences: {email_msg['references']}"

            body = email_msg.get('body')
            if body is None:
                email_content += (
                    f"\n\n[Headers only — request add_emails: ['#{i}'] to upgrade this"
                    f" email to full body. The Quick-ID #{i} will remain unchanged.]"
                )
            else:
                email_content += f"\n\nBody:\n{body}"

            atts = email_msg.get('attachments')
            if atts:
                att_lines = [f"\nAttachments ({len(atts)}):"]
                for idx, att in enumerate(atts, 1):
                    is_text = att['content_type'].startswith('text/') or att['content_type'] == 'application/json'
                    decoded = "text" if is_text else "binary"
                    att_lines.append(f"  [{idx}] {att['filename']}  {att['content_type']}  {att['size']} bytes  [{decoded}]")
                att_lines.append(
                    f"Use add_attachments with email_ref '#{i}', filename, and attachment_index [N] to fetch content."
                )
                email_content += "\n".join(att_lines)

            messages.append({"role": "user", "content": email_content})

        # Note any thread ancestors that could not be found
        if thread_not_available:
            na_lines = ["〶 Thread ancestors not found",
                        "These Message-IDs were referenced in the thread chain but"
                        " could not be found in any IMAP folder (not available in mailbox):"]
            for mid in thread_not_available:
                na_lines.append(f"  <{mid}>")
            messages.append({"role": "user", "content": "\n".join(na_lines)})

        # Gathered emails from iteration (if any)
        if gathered_emails:
            for i, email_msg in enumerate(gathered_emails, len(emails) + 1):
                email_content = (
                    f"〶 Gathered email #{i}\n"
                    f"From: {email_msg['from']}\nTo: {email_msg['to']}"
                )
                if email_msg.get('cc'):
                    email_content += f"\nCC: {email_msg['cc']}"
                email_content += (
                    f"\nSubject: {email_msg['subject']}"
                    f"\nDate: {email_msg['date']}"
                    f"\nMessage-ID: {email_msg['message_id']}"
                )
                if email_msg.get('in_reply_to'):
                    email_content += f"\nIn-Reply-To: {email_msg['in_reply_to']}"
                body = email_msg.get('body')
                if body is None:
                    email_content += f"\n\n[Headers only — use add_emails with Quick-ID #{i} to fetch full body]"
                else:
                    email_content += f"\n\nBody:\n{body}"
                atts = email_msg.get('attachments')
                if atts:
                    att_lines = [f"\nAttachments ({len(atts)}):"]
                    for idx, att in enumerate(atts, 1):
                        is_text = att['content_type'].startswith('text/') or att['content_type'] == 'application/json'
                        decoded = "text" if is_text else "binary"
                        att_lines.append(f"  [{idx}] {att['filename']}  {att['content_type']}  {att['size']} bytes  [{decoded}]")
                    att_lines.append(
                        f"Use add_attachments with email_ref '#{i}', filename, and attachment_index [N] to fetch content."
                    )
                    email_content += "\n".join(att_lines)
                messages.append({"role": "user", "content": email_content})

        # Gathered attachment content (fetched in previous iteration via add_attachments)
        if gathered_attachments:
            for ga in gathered_attachments:
                att_content = (
                    f"〶 Attachment content: {ga['email_ref']} / {ga['filename']}\n"
                    f"{ga['content']}"
                )
                messages.append({"role": "user", "content": att_content})

        # Search results (header-only summaries from search_emails)
        if search_results:
            lines = [f"〶 Email search results ({len(search_results)} total)",
                     "These are header-only. Use add_emails with Message-ID to fetch full bodies."]
            for i, r in enumerate(search_results, 1):
                status_flags = ('READ' if r['read'] else 'UNREAD') + (', STARRED' if r['starred'] else '')
                lines.append(f"\n  [{i}] {status_flags}  Folder: {r['folder']}")
                lines.append(f"  Message-ID:  {r['message_id']}")
                if r['in_reply_to']:
                    lines.append(f"  In-Reply-To: {r['in_reply_to']}")
                if r['references']:
                    lines.append(f"  References:  {r['references']}")
                lines.append(f"  Date:        {r['date']}")
                lines.append(f"  Subject:     {r['subject']}")
                lines.append(f"  From:        {r['from']}")
                lines.append(f"  To:          {r['to']}")
                if r['cc']:
                    lines.append(f"  CC:          {r['cc']}")
            messages.append({"role": "user", "content": "\n".join(lines)})

        # Unavailable documents (permanently failed fetches)
        if failed_fetches:
            unavailable = [id for id, count in failed_fetches.items() if count >= 2]
            if unavailable:
                messages.append({
                    "role": "user",
                    "content": (
                        "〶 Unavailable documents\n"
                        "The following documents were requested but could not be found after retrying. "
                        "Do NOT request them again. Work with the information you have.\n"
                        + "\n".join(f"  - {id}" for id in unavailable)
                    )
                })

        # Searches already tried this run
        if attempted_searches:
            messages.append({
                "role": "user",
                "content": (
                    "〶 Searches tried this run\n"
                    "The following email searches have already been executed. "
                    "Do NOT repeat them. Vary your approach — try different keywords, senders, folders, or date ranges.\n"
                    + "\n".join(f"  - {s}" for s in attempted_searches)
                )
            })

        # Final instruction message
        messages.append({
            "role": "user",
            "content": "Process these emails and provide structured response with your analysis and any actions to take."
        })
        
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "EnvoyResponse",
                    "schema": envoy_schema,
                    "strict": True
                }
            }
        )
        logger.info("LLM call successful.")
        
        # Parse the JSON response
        response_json = json.loads(response.choices[0].message.content)
        return EnvoyResponse.model_validate(response_json)
        
    except Exception as e:
        logger.exception("LLM call failed")
        raise

def send_email(client: IMAPClient, to: str, subject: str, body: str,
               in_reply_to: Optional[str] = None,
               references: Optional[str] = None,
               attachments: Optional[List[Dict[str, str]]] = None):
    """
    Send an email via sendmail, rewriting the address if needed. Stores a copy in Sent.
    attachments: list of dicts with 'filename' and 'content' (plain text).
    """
    deliver_fn, target = resolve_delivery(to)
    _, orig = parseaddr(to)
    if is_envoy(orig or to) or is_envoy(target):
        raise ValueError("Envoy may not send mail to itself")
    if orig and orig != target:
        logger.info(f"Sending email to {orig} (rewritten → {target}) with subject '{subject}'")
    else:
        logger.info(f"Sending email to {target} with subject '{subject}'")
    try:
        raw = deliver_fn(target, subject, body, in_reply_to=in_reply_to,
                         references=references, attachments=attachments)
        logger.info("Email sent successfully.")
        client.append('Sent', raw)
        logger.info("Stored copy in Sent folder.")
    except Exception as e:
        logger.exception("Failed to send email")
        raise


def execute_actions(
    client: IMAPClient,
    response: EnvoyResponse,
    emails: List[Dict[str, Any]],
    original_message_id: str = None,
    iteration_history: Optional[List[Dict[str, Any]]] = None,
    prior_sent_to: Optional[set] = None,
):
    """
    Execute the actions returned by the LLM.

    Args:
        client: IMAP client connection
        response: LLM response with actions
        emails: All emails in context (primary + gathered), in Quick-ID order (#1, #2, ...)
        original_message_id: Message-ID of the email being processed
        iteration_history: History of iterations with notes/emails accessed

    Returns:
        List of failure description strings (empty if all actions succeeded).
    """
    failures = []
    original_email = None

    # Build Quick-ID map: "#1" -> email dict, matching presentation order in call_llm
    quick_id_map = {f"#{i}": em for i, em in enumerate(emails, 1)}

    # Build MID→email map for computing References on outgoing replies
    mid_to_email = {em['message_id']: em for em in emails if em.get('message_id')}

    if original_message_id:
        original_email = next((e for e in emails if e['message_id'] == original_message_id), None)
        if not original_email:
            logger.warning(f"Could not find original email with Message-ID: {original_message_id}")

    def resolve_email_ref(ref: str):
        """Resolve a Quick-ID (#N) or real Message-ID to (imap_id, found_folder, real_mid).
        Returns (None, None, ref) if not found."""
        if ref.startswith('#') and ref in quick_id_map:
            em = quick_id_map[ref]
            real_mid = em['message_id']
            imap_id = em.get('imap_id')
            folder = em.get('imap_folder', 'INBOX')
            if imap_id:
                logger.info(f"  Quick-ID {ref} resolved to {real_mid} (imap_id={imap_id})")
                return imap_id, folder, real_mid
            # imap_id not cached — fall through to HEADER search with real_mid
            ref = real_mid
        # Search by Message-ID header in INBOX then Active
        for search_folder in [TRUSTED_FOLDER, 'INBOX', 'Active']:
            try:
                client.select_folder(search_folder)
                imap_ids = client.search(f'HEADER Message-ID "{ref}"')
                if imap_ids:
                    return imap_ids[0], search_folder, ref
            except Exception:
                pass
        return None, None, ref

    # Move emails (terminal-only action)
    if response.move_emails:
        logger.info(f"Moving {len(response.move_emails)} email(s)...")
    for email_move in response.move_emails:
        imap_id, found_folder, real_mid = resolve_email_ref(email_move.message_id)
        if not imap_id:
            msg = f"Cannot move email {email_move.message_id} — not found in the trusted folder, INBOX or Active"
            logger.warning(f"  {msg}")
            failures.append(msg)
            continue
        target = email_move.folder
        if target.strip().lower() == TRUSTED_FOLDER.lower() and found_folder != TRUSTED_FOLDER:
            if real_mid.strip('<>') not in REFERENCED_IDS:
                msg = f"Not moving {email_move.message_id} to {target}: your UUCP mail did not name it"
                logger.warning(f"  {msg}")
                failures.append(msg)
                continue
            client.select_folder(found_folder)
            client.set_flags(imap_id, ['\\Seen'])   # data, not a new command
        try:
            client.select_folder(found_folder)
            client.move_message(imap_id, target)
            logger.info(f"  Moved email {real_mid} from {found_folder} to {target}")
        except imaplib.IMAP4.error:
            # Move failed - try creating the folder and retrying
            try:
                logger.info(f"  Move failed, attempting to create folder '{target}'...")
                client.create_folder(target)
                logger.info(f"  Created folder '{target}'")
                client.select_folder(found_folder)
                imap_ids = client.search(f'HEADER Message-ID "{real_mid}"')
                if imap_ids:
                    client.move_message(imap_ids[0], target)
                    logger.info(f"  Moved email {real_mid} to {target}")
                else:
                    msg = f"Email {email_move.message_id} not found after folder creation"
                    logger.warning(f"  {msg}")
                    failures.append(msg)
            except Exception:
                msg = f"Failed to create folder or move email {email_move.message_id}"
                logger.exception(f"  {msg}")
                failures.append(msg)
        except Exception:
            msg = f"Failed to move email {email_move.message_id}"
            logger.exception(f"  {msg}")
            failures.append(msg)

    # Delete emails
    if response.delete_emails:
        logger.info(f"Deleting {len(response.delete_emails)} email(s)...")
    for message_id in response.delete_emails:
        imap_id, found_folder, real_mid = resolve_email_ref(message_id)
        if not imap_id:
            msg = f"Cannot delete email {message_id} — not found in the trusted folder, INBOX or Active"
            logger.warning(f"  {msg}")
            failures.append(msg)
            continue
        try:
            client.select_folder(found_folder)
            imap_ids = client.search(f'HEADER Message-ID "{real_mid}"')
            if not imap_ids:
                raise LookupError(f"{real_mid} is no longer in {found_folder}")
            client.delete_message(imap_ids[0])
            client.expunge()
            logger.info(f"  Deleted email {real_mid}")
        except Exception:
            msg = f"Failed to delete email {message_id}"
            logger.exception(f"  {msg}")
            failures.append(msg)
    # Expunge if we deleted anything
    if response.delete_emails:
        try:
            client.expunge()
            logger.info("Expunged deleted emails.")
        except Exception as e:
            logger.exception("Failed to expunge")

    # Send confirmation reply to original sender if appropriate
    # Only send if we didn't already reply to them
    if original_email and response.status == 'complete':
        # Check if we already sent an email to the original sender
        original_sender = map_email_address(original_email['from'])

        already_replied = any(
            map_email_address(email.to) == original_sender
            for email in response.send_emails
        ) or (prior_sent_to is not None and original_sender in prior_sent_to)

        if not already_replied:
            # No reply was sent, so send confirmation/audit email
            send_confirmation_reply(client, response, original_email, iteration_history)

    return failures


# Clean re-add of send_confirmation_reply to remove any hidden/invalid characters
def send_confirmation_reply(
    client: IMAPClient,
    response: EnvoyResponse,
    original_email: Dict[str, Any],
    iteration_history: Optional[List[Dict[str, Any]]] = None
):
    """
    Send a confirmation reply to the original sender with action summary.

    Args:
        response: LLM response with actions taken
        original_email: Original email that triggered processing
        iteration_history: History of iterations with notes/emails accessed
    """
    # Iteration summary
    iteration_summary = []
    if iteration_history:
        iteration_summary.append(f"\n〶 Processing summary")
        iteration_summary.append(f"Total iterations: {len(iteration_history)}")
        iteration_summary.append("")
        for i, iteration_info in enumerate(iteration_history, 1):
            iteration_summary.append(f"Iteration {i}:")
            if iteration_info.get('notes_accessed'):
                iteration_summary.append(f"  Notes accessed: {', '.join(iteration_info['notes_accessed'])}")
            if iteration_info.get('emails_fetched'):
                iteration_summary.append(f"  Emails fetched: {len(iteration_info['emails_fetched'])}")
            iteration_summary.append(f"  Status: {iteration_info.get('status', 'unknown')}")
            iteration_summary.append("")

    # Threshold: inline email bodies up to this count; beyond, use an attachment
    INLINE_EMAIL_BODY_LIMIT = 3

    actions_summary = []
    if response.write_notes:
        actions_summary.append(f"Wrote {len(response.write_notes)} notes:")
        for note in response.write_notes:
            actions_summary.append(f"  - {note.key}")
    if response.send_emails:
        actions_summary.append(f"Sent {len(response.send_emails)} email(s) to third parties:")
        if len(response.send_emails) <= INLINE_EMAIL_BODY_LIMIT:
            for em in response.send_emails:
                actions_summary.append(f"\n--- Email sent to {em.to} ---")
                actions_summary.append(f"Subject: {em.subject}")
                if em.attachments:
                    for a in em.attachments:
                        actions_summary.append(f"[Attachment: {a.filename} ({a.content_type})]")
                actions_summary.append(em.body)
                actions_summary.append("---")
        else:
            for em in response.send_emails:
                att_note = f", {len(em.attachments)} attachment(s)" if em.attachments else ""
                actions_summary.append(f"  - To: {em.to}, Subject: {em.subject}{att_note}")
            actions_summary.append("(Full email bodies attached as sent_emails.txt)")
    if response.move_emails:
        actions_summary.append(f"Moved {len(response.move_emails)} emails:")
        for move in response.move_emails:
            actions_summary.append(f"  - {move.message_id} to {move.folder}")
    if response.delete_emails:
        actions_summary.append(f"Deleted {len(response.delete_emails)} emails")
    if response.delete_notes:
        actions_summary.append(f"Deleted {len(response.delete_notes)} notes:")
        for key in response.delete_notes:
            actions_summary.append(f"  - {key}")
    if not actions_summary:
        actions_summary.append("No actions required.")

    original_subject = original_email.get('subject', '(no subject)')
    if original_subject.startswith('Re: '):
        reply_subject = original_subject
    else:
        reply_subject = f"Re: {original_subject}"

    confirmation_body_parts = [f"Processed your email: {original_subject}"]
    if iteration_summary:
        confirmation_body_parts.extend(iteration_summary)
    confirmation_body_parts.append("\nActions taken:")
    confirmation_body_parts.append(chr(10).join(actions_summary))
    confirmation_body_parts.append(f"\nReasoning: {response.reasoning}")
    confirmation_body_parts.append("\n---\nThis is an automated response from Envoy.")
    confirmation_body_parts.append(f"Original Message-ID: {original_email['message_id']}")

    confirmation_body = chr(10).join(confirmation_body_parts)

    # Build attachment if we exceeded the inline limit
    attachments = None
    if response.send_emails and len(response.send_emails) > INLINE_EMAIL_BODY_LIMIT:
        att_parts = []
        for em in response.send_emails:
            att_parts.append(f"=== To: {em.to} | Subject: {em.subject} ===")
            att_parts.append(em.body)
            att_parts.append("")
        attachments = [{'filename': 'sent_emails.txt', 'content': '\n'.join(att_parts)}]

    try:
        # Build RFC 2822 References: existing chain + trigger MID (how a mail client does it)
        _trigger_refs = original_email.get('references', '').strip()
        _trigger_mid  = original_email.get('message_id', '').strip()
        _out_refs = (_trigger_refs + ' ' + _trigger_mid).strip() if _trigger_refs else _trigger_mid

        send_email(
            client,
            to=original_email['from'],
            subject=reply_subject,
            body=confirmation_body,
            in_reply_to=original_email['message_id'],
            references=_out_refs or None,
            attachments=attachments,
        )
        logger.info(f"Sent confirmation reply to: {original_email['from']}")
    except Exception as e:
        logger.exception(f"Failed to send confirmation reply to {original_email['from']}")


MAX_TOTAL_ITERATIONS = None  # None = unlimited; set to an int to re-enable the hard cap


def _parse_note_value(key: str, value: str) -> dict:
    """
    Parse a NoteWrite value string into a dict suitable for notes_client.write_doc.

    The LLM provides the JSONHTL document as a JSON-encoded string (double-encoded).
    It sometimes encodes double-quotes in codeblock bodies as \\" instead of \" —
    we repair that before parsing so valid JSONHTL is never silently downgraded to
    an old-style text note.
    """
    # First attempt: direct parse
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        pass

    # Repair: LLM sometimes writes \\" (two chars: backslash + bare quote) where
    # it should write \" (one escaped quote). Replace \\" -> \" throughout.
    repaired = re.sub(r'\\\\"', r'\\"', value)
    try:
        parsed = json.loads(repaired)
        logger.warning(f"  Note '{key}': repaired LLM quote-encoding (\\\\\") — stored correctly")
        return parsed
    except json.JSONDecodeError as e2:
        pass

    # Give up parsing — capture the actual parse error location to help diagnose.
    try:
        json.loads(value)
    except json.JSONDecodeError as err:
        ctx_start = max(0, err.pos - 80)
        ctx_end = min(len(value), err.pos + 80)
        raise ValueError(
            f"Note '{key}': value is not valid JSON even after repair. "
            f"Parse error at pos {err.pos}: {err.msg!r}. "
            f"Context: ...{value[ctx_start:ctx_end]!r}..."
        ) from err
    raise ValueError(f"Note '{key}': value is not valid JSON even after repair (unknown error).")


def dispatch_immediate_actions(
    client: IMAPClient,
    response: EnvoyResponse,
    gather_results: List[str],
    mid_to_email: Optional[Dict[str, Any]] = None,
    sent_to_addresses: Optional[set] = None,
) -> None:
    """
    Dispatch actions that execute on EVERY phase immediately:
    write_notes, delete_notes, send_emails.

    Called on every iteration regardless of status.
    sent_to_addresses: if provided, accumulates addresses we sent email to.
    """
    # Write notes
    if response.write_notes:
        logger.info(f"Writing {len(response.write_notes)} note(s)...")
        for note_write in response.write_notes:
            try:
                parsed = _parse_note_value(note_write.key, note_write.value)
                result = notes_client.write_doc(note_write.key, parsed)
                if isinstance(result, str) and result.startswith("Error"):
                    raise RuntimeError(result)
                logger.info(f"  Wrote note: {note_write.key}")
                gather_results.append(f"write_note('{note_write.key}'): OK")
            except Exception as e:
                logger.exception(f"  Failed to write note {note_write.key}")
                gather_results.append(f"write_note('{note_write.key}'): FAILED - {e}")

    # Patch notes
    if response.patch_notes:
        logger.info(f"Patching {len(response.patch_notes)} note(s)...")
        for patch in response.patch_notes:
            try:
                result = notes_client.patch_doc(
                    patch.key, patch.op,
                    block=json.loads(patch.block) if patch.block is not None else None,
                    index=patch.index,
                    fields=json.loads(patch.fields) if patch.fields is not None else None,
                )
                if isinstance(result, dict) and 'error' in result:
                    raise RuntimeError(result['error'])
                logger.info(f"  Patched note: {patch.key} op={patch.op}")
                gather_results.append(f"patch_note('{patch.key}', op='{patch.op}'): OK")
            except Exception as e:
                logger.exception(f"  Failed to patch note {patch.key}")
                gather_results.append(f"patch_note('{patch.key}'): FAILED - {e}")

    # Delete notes
    if response.delete_notes:
        logger.info(f"Deleting {len(response.delete_notes)} note(s)...")
        for key in response.delete_notes:
            try:
                notes_client.delete_doc(key)
                logger.info(f"  Deleted note: {key}")
                gather_results.append(f"delete_note('{key}'): OK")
            except Exception as e:
                logger.exception(f"  Failed to delete note {key}")
                gather_results.append(f"delete_note('{key}'): FAILED - {e}")

    if response.run_jobs:
        gather_results.extend(jex_action.run(response.run_jobs))

    # Send emails — dispatched on every phase
    if response.send_emails:
        logger.info(f"Sending {len(response.send_emails)} email(s)...")
        for email_out in response.send_emails:
            try:
                if len(email_out.body) > EMAIL_BODY_WARN_CHARS:
                    logger.warning(
                        f"  Email body is {len(email_out.body)} chars "
                        f"(>{EMAIL_BODY_WARN_CHARS}). "
                        "Prefer attaching long content from a note instead of inlining it."
                    )
                reply_to = email_out.in_reply_to if email_out.in_reply_to and email_out.in_reply_to.strip() else None
                # Build References chain: look up the in_reply_to email's own references
                out_refs = None
                if reply_to:
                    parent = (mid_to_email or {}).get(reply_to)
                    if parent:
                        _p_refs = parent.get('references', '').strip()
                        _p_mid  = parent.get('message_id', '').strip()
                        out_refs = (_p_refs + ' ' + _p_mid).strip() if _p_refs else _p_mid
                    else:
                        out_refs = reply_to  # best effort: at least include the parent MID
                out_attachments = [
                    {'filename': a.filename, 'content': a.content, 'content_type': a.content_type}
                    for a in (email_out.attachments or [])
                ] or None
                send_email(
                    client,
                    to=email_out.to,
                    subject=email_out.subject,
                    body=email_out.body,
                    in_reply_to=reply_to,
                    references=out_refs or None,
                    attachments=out_attachments,
                )
                att_info = f" with {len(email_out.attachments)} attachment(s)" if email_out.attachments else ""
                logger.info(f"  Sent email to: {email_out.to} subject='{email_out.subject}'{att_info}")
                gather_results.append(f"send_email(to='{email_out.to}', subject='{email_out.subject}'): OK")
                if sent_to_addresses is not None:
                    sent_to_addresses.add(map_email_address(email_out.to))
            except Exception as e:
                logger.exception(f"  Failed to send email to {email_out.to}")
                gather_results.append(f"send_email(to='{email_out.to}'): FAILED - {e}")

# Model tiers — loaded from notes at startup, fallback to hardcoded defaults
# The LLM never selects the model; the phase note declares it.
MODEL_TIERS = {
    'nano': 'gpt-6-luna',           # Cheapest: simple fetches, routing decisions
    'mini': 'gpt-6-luna',           # Mid-tier: moderate gathering/analysis
    'full': 'gpt-6.2-sol',          # Full: code writing, synthesis, completion
}
DEFAULT_MODEL = 'mini'  # Fallback if phase note has no 'model' field


def load_model_tiers():
    """Load model tier mapping from envoy/model-tiers note, fall back to hardcoded if missing."""
    global MODEL_TIERS, DEFAULT_MODEL
    try:
        note_data = notes_client.read_doc('envoy/model-tiers')
        # read_doc returns JSON string, parse it
        if isinstance(note_data, str):
            import json
            note = json.loads(note_data)
        else:
            note = note_data

        if note and isinstance(note, dict):
            tiers = note.get('tiers', {})
            default = note.get('default', 'mini')
            if tiers:
                MODEL_TIERS = tiers
                DEFAULT_MODEL = default
                logger.info(f"Loaded model tiers from notes: {list(MODEL_TIERS.keys())}")
                return
    except Exception as e:
        logger.warning(f"Could not load envoy/model-tiers note: {e}")
    logger.info("Using hardcoded model tiers")


def resolve_model(tier: str) -> str:
    """Resolve a tier name to a model ID, with fallback to DEFAULT_MODEL tier."""
    if tier in MODEL_TIERS:
        return MODEL_TIERS[tier]
    logger.warning(f"Model tier '{tier}' not found in MODEL_TIERS, falling back to '{DEFAULT_MODEL}'")
    return MODEL_TIERS.get(DEFAULT_MODEL, 'gpt-6-luna')

# Idle loop pressure: consecutive iterations with no output in the current phase
IDLE_WARN_THRESHOLD = 2   # idle >= 2: nudge to move on
IDLE_DISCOURAGE_THRESHOLD = 3  # idle >= 3: strong discourage
IDLE_REMOVE_THRESHOLD = 4  # idle >= 4: remove current phase from available list
IDLE_FORCE_THRESHOLD = 5   # idle >= 5: orchestrator overrides, forces transition
TERMINAL_ACTION_MAX_RETRIES = 3  # max times terminal action failures are fed back to LLM


def send_continuation_email(
    original_email: Dict[str, Any],
    iteration: int,
    total_iterations: int,
    working_note: str,
    gathered_notes: List[Dict[str, Any]],
    gathered_emails: List[Dict[str, Any]],
    failed_fetches: Optional[Dict[str, int]] = None,
    attempted_searches: Optional[List[str]] = None,
    bundle_key: str = '',
    current_phase: str = 'gathering',
    idle_count: int = 0,
    park: bool = False,
    client: Optional[IMAPClient] = None,
):
    """
    Store a continuation email with a JSON attachment to resume processing later.

    The JSON attachment has type="continuation" and carries the full state
    needed to resume the processing loop.

    Args:
        original_email: The original email being processed
        iteration: Current iteration number within this run
        total_iterations: Total iterations across all continuations
        working_note: Working note state
        gathered_notes: Notes gathered so far
        gathered_emails: Emails gathered so far
        idle_count: Consecutive idle iterations in current phase (for anti-loop pressure)
    """
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from email.mime.application import MIMEApplication
    from email.utils import make_msgid

    note_keys = [n['key'] for n in gathered_notes]
    email_refs = [
        {'message_id': e['message_id'], 'folder': e.get('imap_folder', '')}
        for e in gathered_emails
    ]

    continuation_data = {
        'type': 'continuation',
        'original_message_id': original_email['message_id'],
        'original_subject': original_email.get('subject', ''),
        'original_from': original_email.get('from', ''),
        'iteration': iteration,
        'total_iterations': total_iterations,
        'working_note': working_note,
        'gathered_note_keys': note_keys,
        'gathered_email_refs': email_refs,
        'failed_fetches': failed_fetches or {},
        'attempted_searches': attempted_searches or [],
        'bundle_key': bundle_key or '',
        'current_phase': current_phase or 'gathering',
        'idle_count': idle_count,
    }

    subject = original_email.get('subject', '(no subject)')
    if not subject.startswith('Re: '):
        subject = f"Re: {subject}"

    # Build MIME message with JSON attachment
    mime_msg = MIMEMultipart()
    mime_msg['From'] = ENVOY_UUCP_FROM
    mime_msg['To'] = 'envoy@pomelo'
    mime_msg['Subject'] = subject
    mime_msg['In-Reply-To'] = original_email['message_id']
    mime_msg['Message-ID'] = make_msgid(domain='pomelo')

    # Build human-readable body with working note and all references
    body_parts = [
        f"Continuation email for: {original_email.get('subject', '(no subject)')}",
        f"From: {original_email.get('from', '(unknown)')}",
        f"Original Message-ID: {original_email['message_id']}",
        f"Iteration: {iteration} (total: {total_iterations})",
        "",
        "=== Working Note ===",
        working_note or "(empty)",
        "",
    ]

    if note_keys:
        body_parts.append("=== Notes in Context ===")
        for key in note_keys:
            body_parts.append(f"  - {key}")
        body_parts.append("")

    if gathered_emails:
        body_parts.append("=== Emails in Context ===")
        for em in gathered_emails:
            folder_info = em.get('imap_folder', '?')
            body_parts.append(f"  - {em['message_id']} [{folder_info}] {em.get('subject', '')}")
        body_parts.append("")

    body_parts.extend([
        "---",
        "This is an automated continuation email from Envoy.",
        "Processing will resume when this email is picked up.",
    ])
    body_text = "\n".join(body_parts)
    mime_msg.attach(MIMEText(body_text, 'plain'))

    json_attachment = MIMEApplication(json.dumps(continuation_data, indent=2), 'json')
    json_attachment.add_header('Content-Disposition', 'attachment', filename='continuation.json')
    mime_msg.attach(json_attachment)

    # Appended directly, so the saved state never travels by mail. A parked
    # ('waiting') run is stored already read: nothing resumes it until a reply
    # arrives, otherwise it would resume at once and loop.
    try:
        flags = '(\\Seen)' if park else ''
        if client is None:
            with IMAPClient(IMAP_HOST) as own:
                own.connection.append(TRUSTED_FOLDER, flags, None, mime_msg.as_bytes())
        else:
            client.connection.append(TRUSTED_FOLDER, flags, None, mime_msg.as_bytes())
        logger.info(f"Stored continuation for {original_email['message_id']} "
                    f"(parked={park}, total iterations: {total_iterations})")
    except Exception:
        logger.exception("Failed to store continuation email")


def load_phase_registry() -> set:
    """Load NON_TERMINAL_PHASES from envoy/states/index note.

    Falls back to the hardcoded defaults in envoy_schema on any error (missing
    note, malformed JSON, notes server unavailable).  TERMINAL_PHASES is never
    loaded from notes — it stays hardcoded as a safety invariant.
    """
    from envoy_schema import NON_TERMINAL_PHASES as _defaults
    _required = {'inbox_scan'}
    try:
        doc = notes_client.read_doc('envoy/states/index')
        if not isinstance(doc, dict):
            logger.warning("Could not load phase registry from notes (key not found or server error) — using hardcoded defaults")
            return set(_defaults) | _required
        phases = doc.get('non_terminal_phases', [])
        if phases:
            loaded = set(phases)
            missing = _required - loaded
            if missing:
                logger.warning(
                    "Phase registry missing required phase(s) %s; adding locally",
                    sorted(missing),
                )
                loaded |= missing
            logger.info(f"Phase registry loaded from notes: {sorted(loaded)}")
            return loaded
        logger.warning("envoy/states/index has no 'non_terminal_phases' field — using hardcoded defaults")
    except Exception as e:
        logger.warning(f"Could not load phase registry from notes ({e}) — using hardcoded defaults")
    return set(_defaults) | _required


def _skip_if_already_replied(client: IMAPClient, folder: str, original_message_id: str) -> bool:
    """Return True if message was already replied to and got moved to Done."""
    if not original_message_id:
        return False
    try:
        client.select_folder('Sent')
        already_replied = client.search(f'HEADER In-Reply-To "{original_message_id}"')
        if already_replied:
            logger.warning(
                f"Already replied to {original_message_id} — skipping reprocessing, moving to Done."
            )
            client.select_folder(folder)
            imap_ids = client.search(f'HEADER Message-ID "{original_message_id}"')
            if imap_ids:
                client.move_message(imap_ids[0], 'Done')
                client.expunge()
            return True
    except Exception as e:
        logger.warning(f"Idempotency check failed (will process anyway): {e}")
    return False


def code_reply(email_msg):
    """(reply, email_msg, referenced_ids) for commands handled without the model."""
    if email_msg.get('continuation'):          # Envoy's own saved state
        return None, email_msg, set()
    return mail_refs.apply(email_msg)


def _finish_with_code_reply(client, folder, email_msg, reply):
    mid = email_msg['message_id']
    send_email(client, email_msg['from'], f"Re: {email_msg.get('subject', '')}", reply, in_reply_to=mid)
    client.select_folder(folder)
    for imap_id in client.search(f'HEADER Message-ID "{mid}"')[:1]:
        client.move_message(imap_id, 'Done')
        client.expunge()


def handle_code_commands(client, folder):
    """
    Answer unread command mail before the model sees anything: otherwise one
    model call can answer several mails at once and the code is bypassed.
    Reads with PEEK so the other mail stays unread.
    """
    client.select_folder(folder)
    messages = []
    for imap_id in client.search('UNSEEN'):
        try:
            messages.append(parse_email_message(client.fetch(imap_id, '(BODY.PEEK[])')))
        except Exception as e:
            logger.warning(f"Could not read message {imap_id} for commands: {e}")
    for email_msg in messages:
        if not email_msg.get('message_id'):
            continue
        reply = code_reply(email_msg)[0]
        if reply is not None and not _skip_if_already_replied(client, folder, email_msg['message_id']):
            _finish_with_code_reply(client, folder, email_msg, reply)


def _prepare_email_processing_state(
    client: IMAPClient,
    email_msg: Dict[str, Any],
    folder_list: List[str],
    drain_note_key: str,
) -> Dict[str, Any]:
    """Prepare per-email iteration state from continuation or fresh trigger email."""
    original_message_id = email_msg['message_id']
    continuation = email_msg.get('continuation')
    continuation_message_id = original_message_id if continuation else None

    if continuation:
        total_iterations = continuation.get('total_iterations', 0)
        if MAX_TOTAL_ITERATIONS is not None and total_iterations >= MAX_TOTAL_ITERATIONS:
            return {
                'skip_due_to_max_total_iterations': True,
                'original_message_id': original_message_id,
                'continuation_message_id': continuation_message_id,
            }

        logger.info(
            f"Resuming from continuation email (iteration {continuation['iteration']}, total {total_iterations})"
        )
        working_note = continuation.get('working_note', '')
        iteration = 1
        total_iteration_count = total_iterations
        failed_fetches = continuation.get('failed_fetches', {})
        attempted_searches = continuation.get('attempted_searches', [])

        gathered_notes = fetch_notes(continuation.get('gathered_note_keys', []))
        email_refs = continuation.get('gathered_email_refs', [])
        if email_refs and isinstance(email_refs[0], str):
            email_refs = [{'message_id': mid, 'folder': ''} for mid in email_refs]
        gathered_emails = []
        if email_refs:
            email_fetches = [
                EmailFetch(message_id=ref['message_id'], folder=ref.get('folder', ''))
                for ref in email_refs
            ]
            gathered_emails = fetch_emails_by_id(client, email_fetches, folder_list)

        orig_mid = continuation.get('original_message_id', '')
        if orig_mid:
            orig_fetches = [EmailFetch(message_id=orig_mid, folder='')]
            orig_emails = fetch_emails_by_id(client, orig_fetches, folder_list)
            if orig_emails:
                email_msg = orig_emails[0]
                original_message_id = email_msg['message_id']
                logger.info(f"Loaded original email: {email_msg['subject']}")
            else:
                logger.warning(
                    f"Could not find original email {orig_mid} - using continuation email body"
                )

        return {
            'skip_due_to_max_total_iterations': False,
            'email_msg': email_msg,
            'original_message_id': original_message_id,
            'continuation_message_id': continuation_message_id,
            'working_note': working_note,
            'iteration': iteration,
            'total_iteration_count': total_iteration_count,
            'failed_fetches': failed_fetches,
            'attempted_searches': attempted_searches,
            'gathered_notes': gathered_notes,
            'gathered_emails': gathered_emails,
            'gathered_attachments': [],
            'iteration_history': [],
            'gather_results': [],
            'search_results': [],
            'sent_to_addresses': set(),
            'bundle_key': continuation.get('bundle_key', ''),
            'current_phase': continuation.get('current_phase', 'gathering'),
            'idle_count': continuation.get('idle_count', 0),
        }

    logger.info(f"Processing email Message-ID: {original_message_id}")
    return {
        'skip_due_to_max_total_iterations': False,
        'email_msg': email_msg,
        'original_message_id': original_message_id,
        'continuation_message_id': continuation_message_id,
        'working_note': "",
        'iteration': 1,
        'total_iteration_count': 0,
        'failed_fetches': {},
        'attempted_searches': [],
        'gathered_notes': [],
        'gathered_emails': [],
        'gathered_attachments': [],
        'iteration_history': [],
        'gather_results': [],
        'search_results': [],
        'sent_to_addresses': set(),
        'bundle_key': drain_note_key or '',
        'current_phase': 'inbox_scan',
        'idle_count': 0,
    }


def _cleanup_continuation_email(
    client: IMAPClient,
    folder: str,
    continuation_message_id: Optional[str],
) -> None:
    """Move processed continuation marker email to Done (best effort)."""
    if not continuation_message_id:
        return
    try:
        client.select_folder(folder)
        imap_ids = client.search(f'HEADER Message-ID "{continuation_message_id}"')
        if imap_ids:
            client.move_message(imap_ids[0], 'Done')
            client.expunge()
            logger.info(f"Moved continuation email {continuation_message_id} to Done")
    except Exception:
        logger.exception(f"Failed to clean up continuation email {continuation_message_id}")


def main(
    api_key: Optional[str] = None,
    max_continuous_iterations: Optional[int] = None,
    start_note_keys: Optional[List[str]] = None,
    folder: str = TRUSTED_FOLDER,
    search_criteria: str = 'UNSEEN'
):
    """
    Main orchestrator entry point.

    Args:
        api_key: OpenAI API key (defaults to OPENAI_API_KEY env var)
        max_continuous_iterations: Maximum iterations before sending continuation email (None = unlimited)
        start_note_keys: Additional context notes loaded after the canonical
            root and README bootstrap (defaults to ['envoy/start'])
        folder: IMAP folder to check (default: INBOX)
        search_criteria: IMAP search criteria (default: UNSEEN)
    """
    lock = open(os.path.join(os.path.expanduser('~'), '.envoy.lock'), 'w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        logger.warning("Another Envoy run holds the lock; leaving it to that one")
        return

    # Get API key.  No key is written here: it comes from the argument or the environment.
    if api_key is None:
        api_key = os.getenv('OPENAI_API_KEY')
    
    if not api_key:
        logger.error("OpenAI API key required. Set OPENAI_API_KEY or pass as argument.")
        raise ValueError("OpenAI API key required. Set OPENAI_API_KEY or pass as argument.")
    
    # Set defaults
    start_note_keys = canonical_start_note_keys(start_note_keys)

    global NON_TERMINAL_PHASES
    NON_TERMINAL_PHASES = load_phase_registry()
    load_model_tiers()

    logger.info("=== Envoy Orchestrator ===")
    logger.info(f"Context notes: {', '.join(repr(key) for key in start_note_keys)}")
    logger.info(f"Folder: {folder}, Criteria: {search_criteria}")

    bootstrap_keys = [key for key in start_note_keys if key in BOOTSTRAP_NOTE_KEYS]
    context_keys = [key for key in start_note_keys if key not in BOOTSTRAP_NOTE_KEYS]
    start_notes = load_start_notes(bootstrap_keys)
    contents_note = load_contents_note()
    start_notes.extend(load_start_notes(context_keys))

    # Single IMAP connection for the entire run
    with IMAPClient(IMAP_HOST) as client:
        logger.info(f"Connected to IMAP host: {IMAP_HOST}")
        folder_list = client.list_folders()
        logger.info(f"Available folders: {', '.join(folder_list)}")

        # Ensure Sent folder exists for storing outbound copies
        if 'Sent' not in folder_list:
            try:
                client.create_folder('Sent')
                folder_list.append('Sent')
                logger.info("Created Sent folder")
            except Exception:
                pass  # May already exist

        if folder not in folder_list:
            client.create_folder(folder)
            folder_list.append(folder)

        # Expunge any messages marked \Deleted before processing
        client.select_folder(folder)
        client.expunge()

        drain_cycle = 0
        while True:
            drain_cycle += 1
            logger.info(f"=== Inbox drain cycle {drain_cycle} ===")

            handle_code_commands(client, folder)
            groups = scan_inbox_headers_for_drain(client, folder=folder)
            if not groups:
                logger.info("Inbox drain complete: no UNSEEN emails remaining.")
                return

            logger.info(f"Inbox scan grouped {sum(len(g['emails']) for g in groups)} email(s) into {len(groups)} group(s)")
            drain_note_key = ''
            try:
                drain_note_key = write_drain_session_note(groups)
            except Exception as e:
                logger.warning(f"Failed to write drain session note: {e}")

            scanned_imap_ids = []
            for group in groups:
                for em in group.get('emails', []):
                    imap_id = em.get('imap_id')
                    if imap_id:
                        scanned_imap_ids.append(imap_id)

            emails = fetch_emails_by_imap_ids(client, folder=folder, message_ids=scanned_imap_ids)
            if not emails:
                logger.info("No full emails fetched after inbox scan; continuing drain loop.")
                continue

            emails = order_emails_by_drain_groups(emails, groups)
            logger.info(f"Drain cycle {drain_cycle}: processing {len(emails)} email(s)")

            # Process each email individually to maintain context and threading
            for email_msg in emails:
                original_message_id = email_msg['message_id']
                if _skip_if_already_replied(client, folder, original_message_id):
                    continue

                state = _prepare_email_processing_state(
                    client,
                    email_msg,
                    folder_list,
                    drain_note_key,
                )

                if state.get('skip_due_to_max_total_iterations'):
                    logger.warning(
                        f"Continuation email hit max total iterations ({MAX_TOTAL_ITERATIONS}) - skipping. Moving to Done."
                    )
                    client.select_folder(folder)
                    imap_ids = client.search(f'HEADER Message-ID "{original_message_id}"')
                    if imap_ids:
                        client.move_message(imap_ids[0], 'Done')
                        client.expunge()
                    continue

                email_msg = state['email_msg']
                original_message_id = state['original_message_id']
                reply, email_msg, referenced = code_reply(email_msg)
                REFERENCED_IDS.clear()
                REFERENCED_IDS.update(referenced)
                if reply is not None:
                    _finish_with_code_reply(client, folder, email_msg, reply)
                    continue
                continuation_message_id = state['continuation_message_id']
                working_note = state['working_note']
                iteration = state['iteration']
                total_iteration_count = state['total_iteration_count']
                failed_fetches = state['failed_fetches']
                attempted_searches = state['attempted_searches']
                gathered_notes = state['gathered_notes']
                gathered_emails = state['gathered_emails']
                gathered_attachments = state['gathered_attachments']
                iteration_history = state['iteration_history']
                gather_results = state['gather_results']
                search_results = state['search_results']
                sent_to_addresses = state['sent_to_addresses']
                bundle_key = state['bundle_key']
                current_phase = state['current_phase']
                idle_count = state['idle_count']
                note_key_listing = None
    
                terminal_action_retries = 0

                # Build email cache and thread chain pool before the iteration loop.
                # For fresh emails there's no bundle note yet; for continuations we load it.
                email_cache = EmailCache()
                _bundle_note_for_chain = None
                if bundle_key:
                    try:
                        _bn_results = fetch_notes([bundle_key])
                        if _bn_results:
                            _bundle_note_for_chain = _bn_results[0]['doc']
                    except Exception:
                        pass
                thread_pool, thread_not_available = fetch_thread_chain(
                    client, email_msg, email_cache, folder_list, _bundle_note_for_chain
                )
    
                while max_continuous_iterations is None or iteration <= max_continuous_iterations:
                    total_iteration_count += 1
    
                    # Select model from phase note (phase owns the model; LLM never chooses)
                    current_model = resolve_model(DEFAULT_MODEL)  # fallback before state note loads
    
                    # Fetch phase instruction note (envoy/states/{current_phase})
                    state_note_doc = None
                    state_note_key = f'envoy/states/{current_phase}'
                    try:
                        state_note_results = fetch_notes([state_note_key])
                        if state_note_results:
                            state_note_doc = state_note_results[0]['doc']
                            logger.info(f"  Loaded state note: {state_note_key}")
                    except Exception:
                        logger.debug(f"  No state note found for phase '{current_phase}' (key: {state_note_key})")
    
                    # Read model from phase note (phase owns the model)
                    if state_note_doc and isinstance(state_note_doc, dict):
                        phase_model_alias = state_note_doc.get('model', DEFAULT_MODEL)
                        current_model = resolve_model(phase_model_alias)
                    logger.info(f"=== Iteration {iteration}/{'∞' if max_continuous_iterations is None else max_continuous_iterations} (total: {total_iteration_count}/{'∞' if MAX_TOTAL_ITERATIONS is None else MAX_TOTAL_ITERATIONS}) === phase={current_phase} model={current_model} idle={idle_count}")
    
                    # Build available-phases block for LLM context.
                    # Derives next phases from the phase note; degrades current-phase option with idle_count.
                    _all_non_terminal = [p for p in NON_TERMINAL_PHASES if p != current_phase]
                    _next_phases = _all_non_terminal  # fallback: all other phases
                    if state_note_doc and isinstance(state_note_doc, dict):
                        _from_note = state_note_doc.get('next_phases', [])
                        if _from_note:
                            _next_phases = _from_note
                    # Always include terminal phases
                    _available = [p for p in _next_phases if p not in (current_phase, 'complete', 'escalate')]
                    _available += ['complete', 'escalate']
                    _phase_lines = ["〶 Available phases",
                                    "Set 'status' to one of these (in preference order):"]
                    for i, p in enumerate(_available, 1):
                        _phase_lines.append(f"  {i}. {p}")
                    # Append current phase with degrading label
                    if idle_count == 0:
                        pass  # current phase not offered by default
                    elif idle_count < IDLE_WARN_THRESHOLD:
                        _phase_lines.append(f"  {len(_available)+1}. {current_phase}  (you may stay)")
                    elif idle_count < IDLE_DISCOURAGE_THRESHOLD:
                        _phase_lines.append(f"  {len(_available)+1}. {current_phase}  (you may stay — but consider moving on, idle iteration {idle_count})")
                    elif idle_count < IDLE_REMOVE_THRESHOLD:
                        _phase_lines.append(f"  {len(_available)+1}. {current_phase}  (remaining is strongly discouraged — idle iteration {idle_count})")
                    # idle_count >= IDLE_REMOVE_THRESHOLD: current phase omitted (cannot stay)
                    if idle_count >= IDLE_REMOVE_THRESHOLD:
                        _phase_lines.append(f"  [staying in {current_phase} is not permitted — {idle_count} idle iterations]")
                    available_phases_block = "\n".join(_phase_lines)
    
                    # Fetch bundle notes if a bundle key is set
                    bundle_notes_list = []
                    if bundle_key:
                        try:
                            bundle_note_results = fetch_notes([bundle_key])
                            if bundle_note_results:
                                bundle_note_doc = bundle_note_results[0]['doc']
                                # Bundle note lists additional note keys to auto-load
                                note_keys_to_load = []
                                if isinstance(bundle_note_doc, dict):
                                    # Support both 'notes' array and content-block format
                                    note_keys_to_load = bundle_note_doc.get('notes', [])
                                if note_keys_to_load:
                                    already_loaded = {n['key'] for n in gathered_notes}
                                    new_keys = [k for k in note_keys_to_load if k not in already_loaded]
                                    if new_keys:
                                        logger.info(f"  Bundle '{bundle_key}' auto-loading: {new_keys}")
                                        extra = fetch_notes(new_keys)
                                        bundle_notes_list = extra
                                        gathered_notes.extend(extra)
                        except Exception:
                            logger.debug(f"  Could not load bundle '{bundle_key}'")
    
                    # Call LLM with current context
                    response = call_llm(
                        thread_pool,
                        start_notes,
                        api_key,
                        iteration=iteration,
                        working_note=working_note,
                        gathered_notes=gathered_notes,
                        gathered_emails=gathered_emails,
                        gathered_attachments=gathered_attachments,
                        contents_note=contents_note,
                        folder_list=folder_list,
                        failed_fetches=failed_fetches,
                        gather_results=gather_results,
                        search_results=search_results,
                        attempted_searches=attempted_searches,
                        model=current_model,
                        max_continuous_iterations=max_continuous_iterations,
                        total_iteration_count=total_iteration_count,
                        state_note=state_note_doc,
                        bundle_notes=bundle_notes_list,
                        current_phase=current_phase,
                        available_phases_block=available_phases_block,
                        thread_not_available=thread_not_available,
                        note_key_listing=note_key_listing,
                    )
                    logger.info(f"LLM Response: Status={response.status}")
                    logger.info(f"  Reasoning: {response.reasoning}")
    
                    # Determine effective next phase (may be overridden by force transition)
                    prev_phase = current_phase
                    effective_status = response.status
    
                    # Force transition if LLM ignored the idle pressure
                    if (idle_count >= IDLE_FORCE_THRESHOLD
                            and effective_status == current_phase
                            and effective_status in NON_TERMINAL_PHASES):
                        _force_next = None
                        if state_note_doc and isinstance(state_note_doc, dict):
                            _force_next = state_note_doc.get('force_next')
                        if not _force_next:
                            _force_next = 'working'  # hardcoded fallback
                        logger.warning(f"  IDLE FORCE: {idle_count} idle iterations in '{current_phase}' — forcing transition to '{_force_next}'")
                        effective_status = _force_next
                        idle_count = 0
    
                    # Update current phase for the next iteration's state note
                    if effective_status in NON_TERMINAL_PHASES:
                        current_phase = effective_status
    
                    # Update bundle key if LLM set one
                    if response.bundle_key:
                        if response.bundle_key != bundle_key:
                            logger.info(f"  Bundle key set: {response.bundle_key}")
                        bundle_key = response.bundle_key
    
                    # Log planned fetch actions if non-terminal
                    if effective_status in NON_TERMINAL_PHASES:
                        if response.list_notes:
                            logger.info("  Will request complete notes key listing")
                        if response.add_notes:
                            logger.info(f"  Will request notes: {response.add_notes}")
                        if response.add_emails:
                            logger.info(f"  Will request emails by ID: {[ef.message_id for ef in response.add_emails]}")
                        if response.add_attachments:
                            logger.info(f"  Will fetch attachments: {[(af.email_ref, af.filename) for af in response.add_attachments]}")
                        if response.list_folders:
                            logger.info("  Will request folder listing")
                        if response.search_emails:
                            logger.info(f"  Will search emails: {len(response.search_emails)} search(es)")
    
                    # Track iteration info
                    notes_in_context = [n['key'] for n in start_notes] + ['CONTENTS']
                    if gathered_notes:
                        notes_in_context.extend([n['key'] for n in gathered_notes])
    
                    iteration_info = {
                        'iteration': iteration,
                        'status': effective_status,
                        'notes_accessed': notes_in_context,
                        'emails_in_context': len(gathered_emails)
                    }
    
                    # --- Dispatch immediate actions (every phase) ---
                    gather_results = []
                    _all_emails_now = thread_pool + gathered_emails
                    _mid_to_email = {em['message_id']: em for em in _all_emails_now if em.get('message_id')}
                    jex_action.CONTEXT.clear()
                    jex_action.CONTEXT.update(
                        original_message_id=original_message_id,
                        original_subject=email_msg.get('subject', ''),
                        working_note=response.working_note,
                        total_iterations=total_iteration_count,
                        bundle_key=bundle_key,
                        current_phase=current_phase,
                        gathered_note_keys=[n['key'] for n in gathered_notes],
                    )
                    dispatch_immediate_actions(client, response, gather_results, mid_to_email=_mid_to_email, sent_to_addresses=sent_to_addresses)
    
                    # If immediate actions (write_notes / patch_notes) had failures and
                    # the LLM declared complete, degrade to working so the LLM sees the
                    # failure on the next iteration and can retry.  Without this guard the
                    # gather_results list is never passed to call_llm again and the failure
                    # is invisible to the LLM.
                    immediate_failures = [r for r in gather_results if ': FAILED' in r]
                    if immediate_failures and effective_status == 'complete':
                        for f in immediate_failures:
                            working_note += f"\n⚠️ ACTION FAILED: {f}"
                            logger.warning(f"  Immediate action failure — degrading complete→working: {f}")
                        effective_status = 'working'
                        current_phase = 'working'
    
                    # --- Terminal phases ---
                    if effective_status == 'complete':
                        logger.info("Status is 'complete' - executing terminal actions...")
                        iteration_history.append(iteration_info)
                        all_emails = thread_pool + gathered_emails
                        failures = execute_actions(client, response, all_emails, original_message_id=original_message_id, iteration_history=iteration_history, prior_sent_to=sent_to_addresses)
                        if failures:
                            terminal_action_retries += 1
                            if terminal_action_retries > TERMINAL_ACTION_MAX_RETRIES:
                                logger.warning(f"  Terminal action failures exceeded max retries ({TERMINAL_ACTION_MAX_RETRIES}) — giving up on actions and marking complete.")
                                logger.info("Processing complete for email.")
                                break
                            # Feed failures back via working note and re-enter loop
                            for f in failures:
                                working_note += f"\n⚠️ ACTION FAILED: {f}"
                                logger.warning(f"  Action failure fed back to LLM: {f}")
                            current_phase = 'working'
                            idle_count += 1
                            iteration += 1
                            continue
                        logger.info("Processing complete for email.")
                        break
    
                    elif effective_status == 'escalate':
                        logger.error("Escalation requested - manual intervention needed.")
                        iteration_history.append(iteration_info)
                        break
    
                    # --- Waiting phase: park until reply ---
                    elif effective_status == WAITING_PHASE:
                        logger.info("Status is 'waiting' - parking run and sending continuation...")
                        iteration_history.append(iteration_info)
                        working_note = response.working_note
                        send_continuation_email(
                            original_email=email_msg,
                            iteration=iteration,
                            total_iterations=total_iteration_count,
                            working_note=working_note,
                            gathered_notes=gathered_notes,
                            gathered_emails=gathered_emails,
                            failed_fetches=failed_fetches,
                            attempted_searches=attempted_searches,
                            bundle_key=bundle_key,
                            current_phase=current_phase,
                            idle_count=idle_count,
                            park=True,
                            client=client,
                        )
                        logger.info("Continuation sent. Run parked.")
                        break
    
                    # --- Non-terminal phases: fetch documents and continue ---
                    elif effective_status in NON_TERMINAL_PHASES:
                        logger.info(f"Status is '{effective_status}' - fetching requested documents...")
    
                        # Log what LLM is requesting
                        requests_summary = []
                        if response.list_notes:
                            requests_summary.append("notes key listing")
                        if response.add_notes:
                            requests_summary.append(f"{len(response.add_notes)} note(s)")
                        if response.add_emails:
                            requests_summary.append(f"{len(response.add_emails)} email(s) by ID")
                        if response.add_attachments:
                            requests_summary.append(f"{len(response.add_attachments)} attachment(s)")
                        if response.list_folders:
                            requests_summary.append("folder listing")
                        if response.search_emails:
                            requests_summary.append(f"{len(response.search_emails)} search(es)")
                        logger.info(f"  LLM requested: {', '.join(requests_summary) if requests_summary else 'nothing new'}")
    
                        # Enumerate the store when requested. Return the complete list in
                        # gather_results so the model can select manageable add_notes batches.
                        if response.list_notes:
                            try:
                                note_keys = list_note_keys()
                                note_key_listing = note_keys
                                gather_results.append(
                                    f"list_notes(): OK ({len(note_keys)} keys)\n" +
                                    "\n".join(f"  - {key!r}" for key in note_keys)
                                )
                                logger.info(f"  Listed {len(note_keys)} note key(s)")
                            except Exception as e:
                                logger.exception("  Failed to list note keys")
                                gather_results.append(f"list_notes(): FAILED - {e}")

                        # Fetch requested notes (skip already-loaded and permanently failed ones)
                        if response.add_notes:
                            already_loaded_keys = {n['key'] for n in gathered_notes}
                            notes_to_fetch = [k for k in response.add_notes
                                              if k not in already_loaded_keys and failed_fetches.get(k, 0) < 2]
                            already_loaded_notes = [k for k in response.add_notes if k in already_loaded_keys]
                            if already_loaded_notes:
                                logger.info(f"  Skipping already-loaded notes: {already_loaded_notes}")
                            skipped_notes = [k for k in response.add_notes if failed_fetches.get(k, 0) >= 2]
                            if skipped_notes:
                                logger.info(f"  Skipping permanently failed notes: {skipped_notes}")
                                for key in skipped_notes:
                                    gather_results.append(f"fetch_note('{key}'): SKIPPED (permanently unavailable)")
                            if notes_to_fetch:
                                logger.info(f"  Fetching {len(notes_to_fetch)} note(s): {notes_to_fetch}")
                                new_notes = fetch_notes(notes_to_fetch)
                                retrieved_keys = {n['key'] for n in new_notes}
                                gathered_notes.extend(new_notes)
                                for key in notes_to_fetch:
                                    if key in retrieved_keys:
                                        gather_results.append(f"fetch_note('{key}'): OK")
                                    else:
                                        failed_fetches[key] = failed_fetches.get(key, 0) + 1
                                        logger.warning(f"  Note '{key}' not found (attempt {failed_fetches[key]})")
                                        gather_results.append(f"fetch_note('{key}'): NOT FOUND")
                                logger.info(f"  Retrieved {len(new_notes)}/{len(notes_to_fetch)} note(s)")
                            iteration_info['notes_requested'] = response.add_notes
    
                        # Fetch requested emails by Message-ID (skip permanently failed ones)
                        new_emails = []  # tracks genuinely new emails fetched this iteration
                        _upgrades_done = 0  # tracks in-place header→full upgrades
                        if response.add_emails:
                            def _mid(s):
                                s = s.strip()
                                if s.startswith('<') and s.endswith('>'):
                                    s = s[1:-1]
                                return s
                            # Build Quick-ID map across the whole current pool
                            _all_pool = thread_pool + gathered_emails
                            _qid_map = {f"#{i}": em for i, em in enumerate(_all_pool, 1)}
    
                            # Split requests: Quick-IDs that point to headers-only pool entries
                            # are upgraded in-place; everything else is a new IMAP fetch.
                            _new_fetches = []
                            for ef in response.add_emails:
                                ref = ef.message_id
                                if ref.startswith('#') and ref in _qid_map:
                                    em = _qid_map[ref]
                                    if em.get('body') is None:
                                        _imap_id = em.get('imap_id')
                                        _folder = em.get('imap_folder', 'INBOX')
                                        if _imap_id:
                                            try:
                                                client.select_folder(_folder)
                                                _raw = client.fetch(_imap_id)
                                                _full = parse_email_message(_raw)
                                                _full['imap_id'] = _imap_id
                                                _full['imap_folder'] = _folder
                                                em.update(_full)
                                                email_cache.put(em)
                                                _upgrades_done += 1
                                                gather_results.append(f"fetch_email('{ref}'): OK (upgraded to full body)")
                                                logger.info(f"  Upgraded pool entry {ref} to full body")
                                            except Exception as _e:
                                                gather_results.append(f"fetch_email('{ref}'): FETCH FAILED: {_e}")
                                                logger.warning(f"  Failed to upgrade {ref}: {_e}")
                                        else:
                                            gather_results.append(f"fetch_email('{ref}'): no imap_id cached")
                                    else:
                                        gather_results.append(f"fetch_email('{ref}'): already have full body")
                                else:
                                    _new_fetches.append(ef)
    
                            # Fetch genuinely new emails (not Quick-ID upgrades)
                            emails_to_fetch = [ef for ef in _new_fetches if failed_fetches.get(ef.message_id, 0) < 2]
                            skipped_emails = [ef.message_id for ef in _new_fetches if failed_fetches.get(ef.message_id, 0) >= 2]
                            if skipped_emails:
                                logger.info(f"  Skipping permanently failed emails: {skipped_emails}")
                                for mid in skipped_emails:
                                    gather_results.append(f"fetch_email('{mid}'): SKIPPED (permanently unavailable)")
                            if emails_to_fetch:
                                fetch_desc = [f"{ef.message_id} (hint: {ef.folder or 'none'})" for ef in emails_to_fetch]
                                logger.info(f"  Fetching {len(emails_to_fetch)} email(s) by ID: {fetch_desc}")
                                new_emails = fetch_emails_by_id(client, emails_to_fetch, folder_list)
                                # Normalize Message-IDs for comparison: strip angle brackets
                                # that the email parser preserves but the LLM typically omits.
                                retrieved_ids = {_mid(e['message_id']) for e in new_emails}
                                gathered_emails.extend(new_emails)
                                for ef in emails_to_fetch:
                                    if _mid(ef.message_id) in retrieved_ids:
                                        gather_results.append(f"fetch_email('{ef.message_id}'): OK")
                                    else:
                                        failed_fetches[ef.message_id] = failed_fetches.get(ef.message_id, 0) + 1
                                        logger.warning(f"  Email '{ef.message_id}' not found (attempt {failed_fetches[ef.message_id]})")
                                        gather_results.append(f"fetch_email('{ef.message_id}'): NOT FOUND in any folder")
                                logger.info(f"  Retrieved {len(new_emails)}/{len(emails_to_fetch)} email(s)")
                            iteration_info['emails_fetched'] = [ef.message_id for ef in response.add_emails]
    
                        # Fetch requested attachment content
                        if response.add_attachments:
                            _all_pool = thread_pool + gathered_emails
                            _qid_map = {f"#{idx}": em for idx, em in enumerate(_all_pool, 1)}
                            for af in response.add_attachments:
                                ref = af.email_ref
                                fname = af.filename
                                att_idx = af.attachment_index  # 1-based or None
                                em = _qid_map.get(ref)
                                if em is None:
                                    gather_results.append(f"fetch_attachment('{ref}', '{fname}'): email not found — check Quick-ID")
                                    logger.warning(f"  Attachment fetch: email ref '{ref}' not found in pool")
                                    continue
                                raw_list = em.get('_attachment_raw', [])
                                # Resolve by index (1-based) or by filename
                                if att_idx is not None:
                                    if att_idx < 1 or att_idx > len(raw_list):
                                        gather_results.append(
                                            f"fetch_attachment('{ref}', '{fname}', index={att_idx}): "
                                            f"index out of range (email has {len(raw_list)} attachment(s))"
                                        )
                                        logger.warning(f"  Attachment fetch: index {att_idx} out of range for {ref}")
                                        continue
                                    raw_entry = raw_list[att_idx - 1]
                                else:
                                    # Filename lookup — warn if duplicates exist
                                    matches = [e for e in raw_list if e['filename'] == fname]
                                    if not matches:
                                        gather_results.append(f"fetch_attachment('{ref}', '{fname}'): attachment not found in email")
                                        logger.warning(f"  Attachment fetch: '{fname}' not in email {ref}")
                                        continue
                                    raw_entry = matches[0]
                                    if len(matches) > 1:
                                        first_idx = raw_list.index(raw_entry) + 1
                                        msg = (
                                            f"fetch_attachment('{ref}', '{fname}'): WARNING — duplicate filename, "
                                            f"returned index {first_idx}; use attachment_index to specify"
                                        )
                                        gather_results.append(msg)
                                        logger.warning(f"  Attachment fetch: duplicate filename '{fname}' in {ref}, returned index {first_idx}")
                                # Decode on demand
                                raw_bytes = raw_entry.get('raw')
                                if raw_bytes is None:
                                    gather_results.append(
                                        f"fetch_attachment('{ref}', '{fname}'): "
                                        f"binary type {raw_entry['content_type']} cannot be decoded to text"
                                    )
                                    logger.info(f"  Attachment fetch: '{fname}' is binary ({raw_entry['content_type']}), skipped")
                                else:
                                    content = filter_text(raw_entry['content_type'], raw_bytes)
                                    if content is None:
                                        gather_results.append(
                                            f"fetch_attachment('{ref}', '{fname}'): "
                                            f"binary type {raw_entry['content_type']} cannot be decoded to text"
                                        )
                                        logger.info(f"  Attachment fetch: '{fname}' is binary ({raw_entry['content_type']}), skipped")
                                    else:
                                        gathered_attachments.append({'email_ref': ref, 'filename': fname, 'content': content})
                                        gather_results.append(
                                            f"fetch_attachment('{ref}', '{fname}'): OK ({len(content)} chars)"
                                        )
                                        logger.info(f"  Attachment fetch: '{fname}' from {ref} — {len(content)} chars")
    
                        # Refresh folder list if requested
                        if response.list_folders:
                            folder_list = client.list_folders()
                            logger.info(f"  Refreshed folder list: {', '.join(folder_list)}")
                            gather_results.append(f"list_folders(): {', '.join(folder_list)}")
    
                        # Search for emails (list of searches, one per folder)
                        if response.search_emails:
                            search_results = []  # Reset search results each iteration
                            for search in response.search_emails:
                                search_desc = f"folder='{search.folder or 'INBOX'}'"
                                if search.search_flags:
                                    search_desc += f" flags={search.search_flags}"
                                if search.sender:
                                    search_desc += f" sender='{search.sender}'"
                                if search.subject_contains:
                                    search_desc += f" subject='{search.subject_contains}'"
                                if search.since:
                                    search_desc += f" since={search.since}"
                                if search.before:
                                    search_desc += f" before={search.before}"
                                logger.info(f"  Searching: {search_desc}")
                                try:
                                    new_results = search_emails_imap(client, search)
                                    search_results.extend(new_results)
                                    logger.info(f"  Found {len(new_results)} result(s)")
                                    gather_results.append(f"search_emails({search_desc}): found {len(new_results)} email(s)")
                                except imaplib.IMAP4.error as e:
                                    logger.warning(f"  Search failed: {e}")
                                    gather_results.append(f"search_emails({search_desc}): IMAP ERROR: {e}")
                                attempted_searches.append(search_desc)
                            iteration_info['emails_searched'] = len(search_results) > 0
                            logger.info(f"  Total search results this iteration: {len(search_results)}")

                        # Drop finished material so large store-wide jobs can work in
                        # bounded batches without carrying every document forever.
                        if response.drop:
                            drop_set = set(response.drop)
                            before_notes = len(gathered_notes)
                            gathered_notes[:] = [n for n in gathered_notes if n['key'] not in drop_set]
                            before_emails = len(gathered_emails)
                            gathered_emails[:] = [
                                e for e in gathered_emails
                                if e.get('message_id') not in drop_set
                                and EmailCache._key(e.get('message_id', '')) not in drop_set
                            ]
                            removed = (before_notes - len(gathered_notes)) + (before_emails - len(gathered_emails))
                            gather_results.append(f"drop(): removed {removed} loaded document(s)")
                            logger.info(f"  Dropped {removed} loaded document(s)")
    
                        # Update idle counter.
                        # An iteration is idle if: no new notes were fetched (all skipped/already loaded),
                        # no notes were written, and no emails were sent.
                        _new_notes_fetched = bool(notes_to_fetch and new_notes) if response.add_notes else False
                        _new_emails_fetched = bool(new_emails) or bool(_upgrades_done)
                        _produced_output = (
                            bool(response.write_notes)
                            or bool(response.send_emails)
                            or bool(response.list_notes)
                            or bool(response.drop)
                            or _new_notes_fetched
                            or _new_emails_fetched
                            or bool(response.search_emails)  # searching counts as activity
                        )
                        if current_phase != prev_phase:
                            idle_count = 0  # phase changed
                            logger.info(f"  Phase transition: {prev_phase} -> {current_phase} (idle reset)")
                        elif _produced_output:
                            idle_count = 0
                        else:
                            idle_count += 1
                            logger.info(f"  Idle iteration {idle_count} in phase '{current_phase}'")
    
                        # Record this iteration
                        iteration_history.append(iteration_info)
    
                        # Update working note for next iteration
                        working_note = response.working_note
    
                        # Check total iteration limit across continuations
                        if MAX_TOTAL_ITERATIONS is not None and total_iteration_count >= MAX_TOTAL_ITERATIONS:
                            logger.warning(f"Hit max total iterations ({MAX_TOTAL_ITERATIONS}) - stopping")
                            break
    
                        # Check if we've hit the per-run iteration limit
                        if max_continuous_iterations is not None and iteration >= max_continuous_iterations:
                            logger.warning(f"Hit max continuous iterations ({max_continuous_iterations}) - sending continuation email")
                            send_continuation_email(
                                original_email=email_msg,
                                iteration=iteration,
                                total_iterations=total_iteration_count,
                                working_note=working_note,
                                gathered_notes=gathered_notes,
                                gathered_emails=gathered_emails,
                                failed_fetches=failed_fetches,
                                attempted_searches=attempted_searches,
                                bundle_key=bundle_key,
                                current_phase=current_phase,
                                idle_count=idle_count,
                                client=client,
                            )
                            break
    
                        # Continue to next iteration
                        iteration += 1
    
                    else:
                        logger.warning(f"Unexpected status: {effective_status}")
                        break
    
                    # Clean up the continuation email itself (move to Done)
                    _cleanup_continuation_email(client, folder, continuation_message_id)

            if drain_note_key:
                logger.info(f"Drain cycle {drain_cycle} session note: {drain_note_key}")

def _module_mtimes() -> Dict[str, float]:
    """Return {filepath: mtime} for all .py files alongside this script."""
    import glob
    script_dir = os.path.dirname(os.path.abspath(__file__))
    result = {}
    for path in glob.glob(os.path.join(script_dir, '*.py')):
        try:
            result[path] = os.path.getmtime(path)
        except OSError:
            pass
    return result


def run_daemon(
    max_continuous_iterations: Optional[int] = None,
    start_note_keys: Optional[List[str]] = None,
    folder: str = TRUSTED_FOLDER,
    reconnect_delay: int = 30,
):
    """
    Run orchestrator as a persistent IMAP IDLE daemon.

    Uses two separate IMAP connections:
      - idle_conn  : dedicated to IDLE; never used for anything else
      - work_conn  : opened per-batch inside main(), closed when done

    On startup, processes any existing UNSEEN mail before entering IDLE.
    Re-enters IDLE after each processing run and after the 28-minute
    keepalive timeout (safely under the typical 30-min server limit).

    Reconnects automatically after transient errors.

    After every IDLE wake (mail or keepalive timeout) checks whether any
    .py module in the script directory has been modified since startup.
    If so, re-execs the process in place (os.execv) so the new code is
    loaded.  The PID is preserved, so the pidfile remains valid.
    """
    import time

    if start_note_keys is None:
        start_note_keys = ['envoy/start']

    logger.info("=== Envoy Daemon starting ===")
    logger.info(f"Watching folder: {folder} via IMAP IDLE")

    # Snapshot module mtimes at startup so we can detect changes.
    baseline_mtimes = _module_mtimes()
    logger.info(f"Watching {len(baseline_mtimes)} module(s) for hot-reload")

    while True:
        idle_conn = None
        try:
            idle_conn = IMAPClient(IMAP_HOST)
            logger.info("IDLE connection established")
            idle_conn.select_folder(folder)

            # Process anything already waiting before we block on IDLE
            _daemon_process_pending(max_continuous_iterations, start_note_keys, folder)

            while True:
                idle_conn.idle_start()
                logger.info("IDLE: watching for new mail...")
                got_mail = idle_conn.idle_check(timeout=1680)
                idle_conn.idle_done()

                # Check for module changes after every wake.
                # baseline_mtimes.get(p) returns None for new files,
                # which != any float mtime, so new files are caught too.
                current_mtimes = _module_mtimes()
                changed = [
                    os.path.basename(p)
                    for p, mt in current_mtimes.items()
                    if baseline_mtimes.get(p) != mt
                ]
                if changed:
                    logger.info(f"Module(s) changed: {', '.join(changed)} — re-execing")
                    idle_conn.close()
                    idle_conn = None
                    os.execv(sys.executable, [sys.executable] + sys.argv)
                    # execv replaces the process; the line below is unreachable
                    # but satisfies linters and makes the intent explicit.
                    return

                if got_mail:
                    logger.info("IDLE: new mail signalled — processing")
                    _daemon_process_pending(max_continuous_iterations, start_note_keys, folder)
                    logger.info("IDLE: processing done — re-entering IDLE")
                else:
                    logger.info("IDLE: keepalive timeout — re-entering IDLE")

        except KeyboardInterrupt:
            logger.info("Daemon interrupted — exiting")
            break
        except ConnectionError as e:
            logger.warning(f"IDLE connection lost: {e} — reconnecting in {reconnect_delay}s")
            time.sleep(reconnect_delay)
        except Exception as e:
            logger.exception(f"Daemon error — reconnecting in {reconnect_delay}s")
            time.sleep(reconnect_delay)
        finally:
            if idle_conn is not None:
                try:
                    idle_conn.close()
                except Exception:
                    pass


def _daemon_process_pending(
    max_continuous_iterations: int,
    start_note_keys: List[str],
    folder: str,
):
    """Open a fresh IMAP connection, run main(), close it. Used by run_daemon()."""
    try:
        main(
            max_continuous_iterations=max_continuous_iterations,
            start_note_keys=start_note_keys,
            folder=folder,
            search_criteria='UNSEEN',
        )
    except Exception:
        logger.exception("Error during daemon processing batch — continuing")


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Envoy email orchestrator')
    parser.add_argument('--daemon', action='store_true',
                        help='Run as persistent IMAP IDLE daemon (default: one-shot)')
    parser.add_argument('--max-iterations', type=int, default=None,
                        help='Maximum continuous iterations before sending continuation email (default: unlimited)')
    parser.add_argument('--start-notes', type=str, default='envoy/start',
                        help='Comma-separated list of context note keys (default: envoy/start)')
    parser.add_argument('--folder', type=str, default=TRUSTED_FOLDER,
                        help=f'IMAP folder to act on (default: {TRUSTED_FOLDER})')
    parser.add_argument('--search', type=str, default='UNSEEN',
                        help='IMAP search criteria (default: UNSEEN)')
    args = parser.parse_args()

    # Parse start notes list
    start_note_keys = [key.strip() for key in args.start_notes.split(',')]

    if args.daemon:
        try:
            run_daemon(
                max_continuous_iterations=args.max_iterations,
                start_note_keys=start_note_keys,
                folder=args.folder,
            )
        except Exception as e:
            logger.exception("Fatal error in daemon")
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
    else:
        try:
            main(
                max_continuous_iterations=args.max_iterations,
                start_note_keys=start_note_keys,
                folder=args.folder,
                search_criteria=args.search
            )
        except Exception as e:
            logger.exception("Fatal error in main")  # PROGRAMMING_RULES: always log stack trace
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)  # PROGRAMMING_RULES: exit nonzero on error
