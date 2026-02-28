#!/usr/bin/env python3
"""
Envoy Orchestrator - Main processing loop

Fetches emails, calls LLM with structured output, executes actions.
Single-pass processing (no iteration yet).
"""

import sys
import os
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


# Logging setup
logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] %(levelname)s %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
logger = logging.getLogger("envoy.orchestrator")

# Add gdata-server to path for notes_client import
sys.path.insert(0, '/home/john/py/gdata-server')
import notes_client

from imap_client import IMAPClient
from envoy_schema import (
    EnvoyResponse, EmailFetch,
    NON_TERMINAL_PHASES, TERMINAL_PHASES, WAITING_PHASE,
)
from webdav_deliver import WebDAVDelivery
import openai


# Configuration
IMAP_HOST = 'imap'
START_NOTE = 'envoy/start'  # Initial context note, always loaded
EMAIL_BODY_WARN_CHARS = 4000  # Log a warning if outbound email body exceeds this length


def deliver_via_mail(to: str, subject: str, body: str,
                     from_addr: str = 'Envoy <envoy@critchley.biz>',
                     in_reply_to: str = None) -> bytes:
    """Deliver an email via sendmail. Returns raw message bytes."""
    msg = EmailMessage()
    msg['From'] = from_addr
    msg['To'] = to
    msg['Subject'] = subject
    msg['Date'] = formatdate(localtime=True)
    msg['Message-ID'] = make_msgid(domain='critchley.biz')
    if in_reply_to:
        msg['In-Reply-To'] = in_reply_to
    msg.set_content(body)
    raw = msg.as_bytes()
    logger.info(f"Sending email via sendmail to {to}")
    subprocess.run(['/usr/sbin/sendmail', '-t'], input=raw, check=True)
    return raw


# Address rewriting: outbound addresses blocked by remote servers are rewritten
# to local aliases, all delivered via sendmail.
EMAIL_REWRITE = {
    'john.critchley@bluewin.ch': 'john@critchley.biz',
    'jsr_critchley@hotmail.com': 'john.envoy@critchley.biz',
}


def resolve_delivery(raw: str):
    """
    Clean a raw email address and resolve the delivery target.

    Returns (deliver_via_mail, target_address), rewriting the address if needed.
    """
    _, addr = parseaddr(raw)
    if not addr:
        addr = raw.strip()
    return deliver_via_mail, EMAIL_REWRITE.get(addr, addr)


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
    # Extract text body and check for JSON attachments
    body = ""
    continuation = None
    if msg.is_multipart():
        for part in msg.walk():
            content_type = part.get_content_type()
            if content_type == 'text/plain' and not body:
                body = part.get_content()
            elif content_type == 'application/json':
                try:
                    payload = part.get_content()
                    if isinstance(payload, bytes):
                        payload = payload.decode('utf-8')
                    data = json.loads(payload)
                    if isinstance(data, dict) and data.get('type') == 'continuation':
                        continuation = data
                except (json.JSONDecodeError, UnicodeDecodeError):
                    pass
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
    if continuation:
        parsed['continuation'] = continuation
        logger.info(f"Parsed continuation email: {parsed['subject']} (iteration {continuation.get('iteration', '?')}, total {continuation.get('total_iterations', '?')})")
    else:
        logger.info(f"Parsed email: {parsed['subject']} from {parsed['from']} (Message-ID: {parsed['message_id']})")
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
    default_order = ['INBOX', 'Done', 'Sent'] + [f for f in folder_list if f not in ('INBOX', 'Done', 'Sent')]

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
            result['subject'] = line[8:].strip()
        elif lower.startswith('from:'):
            result['from'] = line[5:].strip()
        elif lower.startswith('to:'):
            result['to'] = line[3:].strip()
        elif lower.startswith('cc:'):
            result['cc'] = line[3:].strip()
        elif lower.startswith('message-id:'):
            result['message_id'] = line[11:].strip()
        elif lower.startswith('in-reply-to:'):
            result['in_reply_to'] = line[12:].strip()
        elif lower.startswith('references:'):
            result['references'] = line[11:].strip()
    result['read'] = '\\Seen' in flags_str
    result['starred'] = '\\Flagged' in flags_str
    return result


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
        criteria_parts.append(f'FROM "{search.sender}"')
    if search.subject_contains:
        criteria_parts.append(f'SUBJECT "{search.subject_contains}"')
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
    contents_note: Optional[Dict[str, Any]] = None,
    folder_list: Optional[List[str]] = None,
    failed_fetches: Optional[Dict[str, int]] = None,
    gather_results: Optional[List[str]] = None,
    search_results: Optional[List[Dict[str, Any]]] = None,
    attempted_searches: Optional[List[str]] = None,
    model: str = 'gpt-5.2-chat-latest',
    max_continuous_iterations: int = 8,
    total_iteration_count: int = 1,
    state_note: Optional[Dict[str, Any]] = None,
    bundle_notes: Optional[List[Dict[str, Any]]] = None,
    current_phase: str = 'triage',
    available_phases_block: str = '',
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
        envoy_schema = json.load(f)

    try:
        # Build messages list with separate objects
        messages = []

        # System message
        messages.append({
            "role": "system",
            "content": (
                "You are Envoy, an email-native AI agent. "
                "Process emails and decide on actions. "
                "Return structured responses using the EnvoyResponse schema."
            )
        })

        # Start notes as separate messages
        for start_note_data in start_notes:
            messages.append({
                "role": "user",
                "content": f"=== INITIAL CONTEXT: {start_note_data['key']} ===\n{json.dumps(start_note_data['doc'], indent=2)}"
            })

        # CONTENTS note for note discovery
        if contents_note:
            messages.append({
                "role": "user",
                "content": f"=== NOTES INDEX (CONTENTS) ===\n{json.dumps(contents_note, indent=2)}"
            })

        # Phase instruction note (envoy/states/{phase}) — guidance for current phase
        if state_note:
            messages.append({
                "role": "user",
                "content": f"=== PHASE INSTRUCTIONS: {current_phase.upper()} ===\n{json.dumps(state_note, indent=2)}"
            })

        # Bundle notes — auto-loaded context for this thread/topic
        if bundle_notes:
            for bn in bundle_notes:
                messages.append({
                    "role": "user",
                    "content": f"=== BUNDLE CONTEXT: {bn['key']} ===\n{json.dumps(bn['doc'], indent=2)}"
                })

        # Available IMAP folders
        if folder_list:
            messages.append({
                "role": "user",
                "content": f"=== AVAILABLE IMAP FOLDERS ===\n{', '.join(folder_list)}"
            })

        # Iteration info with available phases
        iter_content = (
            f"=== ITERATION {iteration}/{max_continuous_iterations} this run "
            f"(total: {total_iteration_count}/{MAX_TOTAL_ITERATIONS}) ===\n"
            f"Current phase: {current_phase}\n"
        )
        if available_phases_block:
            iter_content += available_phases_block + "\n"
        iter_content += (
            "Set 'status' to the next phase from the available list above.\n"
            "Set 'bundle_key' if you have identified or created a context bundle for this thread."
        )
        messages.append({"role": "user", "content": iter_content})

        # Working note from previous iteration (if any)
        if working_note:
            messages.append({
                "role": "user",
                "content": f"=== WORKING NOTE (from previous iteration) ===\n{working_note}"
            })

        # Results from previous iteration's gathering actions
        if gather_results:
            messages.append({
                "role": "user",
                "content": "=== RESULTS FROM PREVIOUS ITERATION ===\n" + "\n".join(f"  {r}" for r in gather_results)
            })

        # Gathered notes (if any)
        if gathered_notes:
            notes_content = "=== GATHERED NOTES ===\n"
            for note_data in gathered_notes:
                notes_content += f"\n--- Note: {note_data['key']} ---\n"
                notes_content += json.dumps(note_data['doc'], indent=2) + "\n"
            messages.append({
                "role": "user",
                "content": notes_content
            })

        # Each email as separate message
        for i, email_msg in enumerate(emails, 1):
            email_content = f"""--- Email {i} ---
From: {email_msg['from']}
To: {email_msg['to']}
Subject: {email_msg['subject']}
Date: {email_msg['date']}
Message-ID: {email_msg['message_id']}"""

            if email_msg['in_reply_to']:
                email_content += f"\nIn-Reply-To: {email_msg['in_reply_to']}"

            email_content += f"\n\nBody:\n{email_msg['body']}"

            messages.append({
                "role": "user",
                "content": email_content
            })

        # Gathered emails from iteration (if any)
        if gathered_emails:
            for i, email_msg in enumerate(gathered_emails, len(emails) + 1):
                email_content = f"""--- Gathered Email {i} ---
From: {email_msg['from']}
To: {email_msg['to']}
Subject: {email_msg['subject']}
Date: {email_msg['date']}
Message-ID: {email_msg['message_id']}"""

                if email_msg['in_reply_to']:
                    email_content += f"\nIn-Reply-To: {email_msg['in_reply_to']}"

                email_content += f"\n\nBody:\n{email_msg['body']}"

                messages.append({
                    "role": "user",
                    "content": email_content
                })

        # Search results (header-only summaries from search_emails)
        if search_results:
            lines = [f"=== EMAIL SEARCH RESULTS ({len(search_results)} total) ===",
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
                        "=== UNAVAILABLE DOCUMENTS ===\n"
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
                    "=== SEARCHES TRIED THIS RUN ===\n"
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

def send_email(client: IMAPClient, to: str, subject: str, body: str, in_reply_to: Optional[str] = None):
    """
    Send an email via sendmail, rewriting the address if needed. Stores a copy in Sent.
    """
    deliver_fn, target = resolve_delivery(to)
    logger.info(f"Sending email to {target} with subject '{subject}'")
    try:
        raw = deliver_fn(target, subject, body, in_reply_to=in_reply_to)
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
        emails: Original email list (for context)
        original_message_id: Message-ID of the email being processed
        iteration_history: History of iterations with notes/emails accessed
    """
    original_email = None
    msg_id_map = {email['message_id']: email['imap_id'] for email in emails}
    if original_message_id:
        original_email = next((e for e in emails if e['message_id'] == original_message_id), None)
        if not original_email:
            logger.warning(f"Could not find original email with Message-ID: {original_message_id}")

    # Move emails (terminal-only action)
    if response.move_emails:
        logger.info(f"Moving {len(response.move_emails)} email(s)...")
    for email_move in response.move_emails:
        # Re-lookup by Message-ID in INBOX first, then Active (avoid scanning Done/Sent)
        found_folder = None
        imap_id = None
        for search_folder in ['INBOX', 'Active']:
            try:
                client.select_folder(search_folder)
                imap_ids = client.search(f'HEADER Message-ID "{email_move.message_id}"')
                if imap_ids:
                    imap_id = imap_ids[0]
                    found_folder = search_folder
                    break
            except Exception:
                pass
        if not imap_id:
            logger.warning(f"  Cannot move email {email_move.message_id} - not found in INBOX or Active")
            continue
        target = email_move.folder
        try:
            client.move_message(imap_id, target)
            logger.info(f"  Moved email {email_move.message_id} from {found_folder} to {target}")
        except imaplib.IMAP4.error:
            # Move failed - try creating the folder and retrying
            try:
                logger.info(f"  Move failed, attempting to create folder '{target}'...")
                client.create_folder(target)
                logger.info(f"  Created folder '{target}'")
                client.select_folder(found_folder)
                imap_ids = client.search(f'HEADER Message-ID "{email_move.message_id}"')
                if imap_ids:
                    client.move_message(imap_ids[0], target)
                    logger.info(f"  Moved email {email_move.message_id} to {target}")
                else:
                    logger.warning(f"  Email {email_move.message_id} not found after folder creation")
            except Exception:
                logger.exception(f"  Failed to create folder or move email {email_move.message_id}")
        except Exception:
            logger.exception(f"  Failed to move email {email_move.message_id}")
    # Delete emails
    if response.delete_emails:
        logger.info(f"Deleting {len(response.delete_emails)} email(s)...")
    for message_id in response.delete_emails:
        # Re-lookup by Message-ID header to get a valid sequence number
        imap_ids = client.search(f'HEADER Message-ID "{message_id}"')
        if not imap_ids:
            logger.warning(f"  Cannot delete email {message_id} - not found in INBOX")
            continue
        try:
            client.delete_message(imap_ids[0])
            logger.info(f"  Deleted email {message_id}")
        except Exception:
            logger.exception(f"  Failed to delete email {message_id}")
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
        iteration_summary.append(f"\n=== Processing Summary ===")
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

    actions_summary = []
    if response.write_notes:
        actions_summary.append(f"Wrote {len(response.write_notes)} notes:")
        for note in response.write_notes:
            actions_summary.append(f"  - {note.key}")
    if response.send_emails:
        actions_summary.append(f"Sent {len(response.send_emails)} additional emails:")
        for email in response.send_emails:
            actions_summary.append(f"  - To: {email.to}, Subject: {email.subject}")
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
    try:
        send_email(
            client,
            to=original_email['from'],
            subject=reply_subject,
            body=confirmation_body,
            in_reply_to=original_email['message_id']
        )
        logger.info(f"Sent confirmation reply to: {original_email['from']}")
    except Exception as e:
        logger.exception(f"Failed to send confirmation reply to {original_email['from']}")


MAX_TOTAL_ITERATIONS = 24  # Hard limit across all continuations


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
    except json.JSONDecodeError:
        pass

    # Give up parsing — raise so the caller logs the failure rather than silently
    # storing garbage in an old-style text note.
    raise ValueError(f"Note '{key}': value is not valid JSON even after repair. "
                     f"First 200 chars: {value[:200]!r}")


def dispatch_immediate_actions(
    client: IMAPClient,
    response: EnvoyResponse,
    gather_results: List[str],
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
                notes_client.write_doc(note_write.key, parsed)
                logger.info(f"  Wrote note: {note_write.key}")
                gather_results.append(f"write_note('{note_write.key}'): OK")
            except Exception as e:
                logger.exception(f"  Failed to write note {note_write.key}")
                gather_results.append(f"write_note('{note_write.key}'): FAILED - {e}")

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
                send_email(
                    client,
                    to=email_out.to,
                    subject=email_out.subject,
                    body=email_out.body,
                    in_reply_to=reply_to,
                )
                logger.info(f"  Sent email to: {email_out.to} subject='{email_out.subject}'")
                gather_results.append(f"send_email(to='{email_out.to}', subject='{email_out.subject}'): OK")
                if sent_to_addresses is not None:
                    sent_to_addresses.add(map_email_address(email_out.to))
            except Exception as e:
                logger.exception(f"  Failed to send email to {email_out.to}")
                gather_results.append(f"send_email(to='{email_out.to}'): FAILED - {e}")

# Model tiers — resolved by orchestrator from phase note 'model' field.
# The LLM never selects the model; the phase note declares it.
MODEL_TIERS = {
    'nano': 'gpt-4.1-nano',         # Cheapest: simple fetches, routing decisions
    'mini': 'gpt-4.1-mini',         # Mid-tier: moderate gathering/analysis
    'full': 'gpt-5.2-chat-latest',  # Full: code writing, synthesis, completion
}
DEFAULT_MODEL = 'mini'  # Fallback if phase note has no 'model' field

# Idle loop pressure: consecutive iterations with no output in the current phase
IDLE_WARN_THRESHOLD = 2   # idle >= 2: nudge to move on
IDLE_DISCOURAGE_THRESHOLD = 3  # idle >= 3: strong discourage
IDLE_REMOVE_THRESHOLD = 4  # idle >= 4: remove current phase from available list
IDLE_FORCE_THRESHOLD = 5   # idle >= 5: orchestrator overrides, forces transition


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
):
    """
    Send a continuation email with a JSON attachment to resume processing later.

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
    import smtplib
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from email.mime.application import MIMEApplication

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
    mime_msg['From'] = 'Envoy <envoy@critchley.biz>'
    mime_msg['To'] = 'envoy@critchley.biz'
    mime_msg['Subject'] = subject
    mime_msg['In-Reply-To'] = original_email['message_id']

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

    try:
        with smtplib.SMTP('localhost') as smtp:
            smtp.send_message(mime_msg)
        logger.info(f"Sent continuation email for {original_email['message_id']} (total iterations: {total_iterations})")
    except Exception as e:
        logger.exception("Failed to send continuation email")

    # Store a copy in IMAP Sent for debugging / immediate recovery
    try:
        from imap_client import IMAPClient as _IMAPClient
        import netrc as _netrc
        _secrets = _netrc.netrc()
        _auth = _secrets.authenticators('imap')
        _c = _IMAPClient('imap')
        _c.login(_auth[0], _auth[2])
        _c.append('Sent', mime_msg.as_bytes())
        _c.logout()
        logger.info("Stored continuation copy in Sent folder.")
    except Exception:
        pass  # Sent copy is best-effort


def main(
    api_key: Optional[str] = None,
    max_continuous_iterations: int = 8,
    start_note_keys: Optional[List[str]] = None,
    folder: str = 'INBOX',
    search_criteria: str = 'UNSEEN'
):
    """
    Main orchestrator entry point.

    Args:
        api_key: OpenAI API key (defaults to OPENAI_API_KEY env var)
        max_continuous_iterations: Maximum iterations before sending continuation email (default 8)
        start_note_keys: List of note keys to load as context (defaults to ['envoy/start'])
        folder: IMAP folder to check (default: INBOX)
        search_criteria: IMAP search criteria (default: UNSEEN)
    """
    # Get API key
    if api_key is None:
        api_key = os.getenv('OPENAI_API_KEY')
    
    if not api_key:
        logger.error("OpenAI API key required. Set OPENAI_API_KEY or pass as argument.")
        raise ValueError("OpenAI API key required. Set OPENAI_API_KEY or pass as argument.")
    
    # Set defaults
    if start_note_keys is None:
        start_note_keys = ['envoy/start']

    logger.info("=== Envoy Orchestrator ===")
    logger.info(f"Context notes: {', '.join(start_note_keys)}")
    logger.info(f"Folder: {folder}, Criteria: {search_criteria}")

    start_notes = load_start_notes(start_note_keys)
    contents_note = load_contents_note()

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

        # Expunge any messages marked \Deleted before processing
        client.select_folder(folder)
        client.expunge()

        emails = fetch_unread_emails(client, folder=folder, search_criteria=search_criteria)
        logger.info(f"Found {len(emails)} email(s)")
        if not emails:
            logger.info("No emails found. Exiting.")
            return

        # Process each email individually to maintain context and threading
        for email_msg in emails:
            original_message_id = email_msg['message_id']

            # Check if this is a continuation email
            continuation = email_msg.get('continuation')
            continuation_message_id = original_message_id if continuation else None
            if continuation:
                total_iterations = continuation.get('total_iterations', 0)
                if total_iterations >= MAX_TOTAL_ITERATIONS:
                    logger.warning(f"Continuation email hit max total iterations ({MAX_TOTAL_ITERATIONS}) - skipping. Moving to Done.")
                    # Move continuation email to Done
                    client.select_folder(folder)
                    imap_ids = client.search(f'HEADER Message-ID "{original_message_id}"')
                    if imap_ids:
                        client.move_message(imap_ids[0], 'Done')
                        client.expunge()
                    continue

                logger.info(f"Resuming from continuation email (iteration {continuation['iteration']}, total {total_iterations})")
                # Pre-populate state from continuation data
                working_note = continuation.get('working_note', '')
                iteration = 1  # Local iteration resets each run
                total_iteration_count = total_iterations
                failed_fetches = continuation.get('failed_fetches', {})
                attempted_searches = continuation.get('attempted_searches', [])

                # Re-fetch gathered notes and emails from continuation
                gathered_notes = fetch_notes(continuation.get('gathered_note_keys', []))
                # Re-fetch gathered emails with folder hints from continuation
                email_refs = continuation.get('gathered_email_refs', [])
                # Support legacy format (list of plain Message-ID strings)
                if email_refs and isinstance(email_refs[0], str):
                    email_refs = [{'message_id': mid, 'folder': ''} for mid in email_refs]
                gathered_emails = []
                if email_refs:
                    email_fetches = [EmailFetch(message_id=ref['message_id'], folder=ref.get('folder', '')) for ref in email_refs]
                    gathered_emails = fetch_emails_by_id(client, email_fetches, folder_list)

                # The original email being processed is referenced in continuation
                # Fetch it so LLM has context
                orig_mid = continuation.get('original_message_id', '')
                if orig_mid:
                    orig_fetches = [EmailFetch(message_id=orig_mid, folder='')]
                    orig_emails = fetch_emails_by_id(client, orig_fetches, folder_list)
                    if orig_emails:
                        email_msg = orig_emails[0]  # Replace continuation email with original
                        original_message_id = email_msg['message_id']  # Update to original's ID
                        logger.info(f"Loaded original email: {email_msg['subject']}")
                    else:
                        logger.warning(f"Could not find original email {orig_mid} - using continuation email body")

                iteration_history = []
                gather_results = []
                search_results = []
                sent_to_addresses: set = set()
                bundle_key = continuation.get('bundle_key', '')
                current_phase = continuation.get('current_phase', 'gathering')
                idle_count = continuation.get('idle_count', 0)
            else:
                logger.info(f"Processing email Message-ID: {original_message_id}")
                bundle_key = ''
                current_phase = 'triage'
                iteration = 1
                working_note = ""
                gathered_notes = []
                gathered_emails = []
                iteration_history = []
                total_iteration_count = 0
                failed_fetches = {}  # id -> attempt count
                attempted_searches = []  # search descriptions tried this run
                gather_results = []
                search_results = []
                sent_to_addresses: set = set()
                idle_count = 0

            while iteration <= max_continuous_iterations:
                total_iteration_count += 1

                # Select model from phase note (phase owns the model; LLM never chooses)
                current_model = MODEL_TIERS[DEFAULT_MODEL]  # fallback before state note loads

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
                    current_model = MODEL_TIERS.get(phase_model_alias, MODEL_TIERS[DEFAULT_MODEL])
                logger.info(f"=== Iteration {iteration}/{max_continuous_iterations} (total: {total_iteration_count}/{MAX_TOTAL_ITERATIONS}) === phase={current_phase} model={current_model} idle={idle_count}")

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
                _phase_lines = ["=== AVAILABLE PHASES ===",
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
                    [email_msg],
                    start_notes,
                    api_key,
                    iteration=iteration,
                    working_note=working_note,
                    gathered_notes=gathered_notes,
                    gathered_emails=gathered_emails,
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
                    if response.add_notes:
                        logger.info(f"  Will request notes: {response.add_notes}")
                    if response.add_emails:
                        logger.info(f"  Will request emails by ID: {[ef.message_id for ef in response.add_emails]}")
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
                dispatch_immediate_actions(client, response, gather_results, sent_to_addresses=sent_to_addresses)

                # --- Terminal phases ---
                if effective_status == 'complete':
                    logger.info("Status is 'complete' - executing terminal actions...")
                    iteration_history.append(iteration_info)
                    all_emails = [email_msg] + gathered_emails
                    execute_actions(client, response, all_emails, original_message_id=original_message_id, iteration_history=iteration_history, prior_sent_to=sent_to_addresses)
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
                    )
                    logger.info("Continuation sent. Run parked.")
                    break

                # --- Non-terminal phases: fetch documents and continue ---
                elif effective_status in NON_TERMINAL_PHASES:
                    logger.info(f"Status is '{effective_status}' - fetching requested documents...")

                    # Log what LLM is requesting
                    requests_summary = []
                    if response.add_notes:
                        requests_summary.append(f"{len(response.add_notes)} note(s)")
                    if response.add_emails:
                        requests_summary.append(f"{len(response.add_emails)} email(s) by ID")
                    if response.list_folders:
                        requests_summary.append("folder listing")
                    if response.search_emails:
                        requests_summary.append(f"{len(response.search_emails)} search(es)")
                    logger.info(f"  LLM requested: {', '.join(requests_summary) if requests_summary else 'nothing new'}")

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
                    if response.add_emails:
                        emails_to_fetch = [ef for ef in response.add_emails if failed_fetches.get(ef.message_id, 0) < 2]
                        skipped_emails = [ef.message_id for ef in response.add_emails if failed_fetches.get(ef.message_id, 0) >= 2]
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
                            def _mid(s): return s.strip().strip('<>')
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

                    # Update idle counter.
                    # An iteration is idle if: no new notes were fetched (all skipped/already loaded),
                    # no notes were written, and no emails were sent.
                    _new_notes_fetched = bool(notes_to_fetch and new_notes) if response.add_notes else False
                    _new_emails_fetched = bool(response.add_emails and 'new_emails' in dir()) and bool(new_emails)
                    _produced_output = (
                        bool(response.write_notes)
                        or bool(response.send_emails)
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
                    if total_iteration_count >= MAX_TOTAL_ITERATIONS:
                        logger.warning(f"Hit max total iterations ({MAX_TOTAL_ITERATIONS}) - stopping")
                        break

                    # Check if we've hit the per-run iteration limit
                    if iteration >= max_continuous_iterations:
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
                        )
                        break

                    # Continue to next iteration
                    iteration += 1

                else:
                    logger.warning(f"Unexpected status: {effective_status}")
                    break

            # Clean up the continuation email itself (move to Done)
            if continuation_message_id:
                try:
                    client.select_folder(folder)
                    imap_ids = client.search(f'HEADER Message-ID "{continuation_message_id}"')
                    if imap_ids:
                        client.move_message(imap_ids[0], 'Done')
                        client.expunge()
                        logger.info(f"Moved continuation email {continuation_message_id} to Done")
                except Exception as e:
                    logger.exception(f"Failed to clean up continuation email {continuation_message_id}")

if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Envoy email orchestrator')
    parser.add_argument('--max-iterations', type=int, default=8,
                        help='Maximum continuous iterations before sending continuation email (default: 8)')
    parser.add_argument('--start-notes', type=str, default='envoy/start',
                        help='Comma-separated list of context note keys (default: envoy/start)')
    parser.add_argument('--folder', type=str, default='INBOX',
                        help='IMAP folder to check (default: INBOX)')
    parser.add_argument('--search', type=str, default='UNSEEN',
                        help='IMAP search criteria (default: UNSEEN)')
    args = parser.parse_args()

    # Parse start notes list
    start_note_keys = [key.strip() for key in args.start_notes.split(',')]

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
