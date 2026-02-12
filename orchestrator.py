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
from email.parser import BytesParser
from typing import List, Dict, Any, Optional
import subprocess
import logging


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
from envoy_schema import EnvoyResponse
import openai


# Configuration
IMAP_HOST = 'imap'
START_NOTE = 'envoy/start'  # Initial context note, always loaded


def parse_email_message(raw_bytes: bytes) -> Dict[str, Any]:
    """
    Parse raw email bytes into structured data.
    
    Args:
        raw_bytes: Raw email message bytes from IMAP
    
    Returns:
        Dictionary with parsed email fields
    """
    msg = BytesParser(policy=policy.default).parsebytes(raw_bytes)
    # Extract text body
    body = ""
    if msg.is_multipart():
        for part in msg.walk():
            content_type = part.get_content_type()
            if content_type == 'text/plain':
                body = part.get_content()
                break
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
    logger.info(f"Parsed email: {parsed['subject']} from {parsed['from']} (Message-ID: {parsed['message_id']})")
    return parsed


def fetch_unread_emails(folder: str = 'INBOX', search_criteria: str = 'UNSEEN') -> List[Dict[str, Any]]:
    """
    Fetch emails from specified folder matching search criteria.

    Args:
        folder: IMAP folder to search (default: INBOX)
        search_criteria: IMAP search criteria (default: UNSEEN)

    Returns:
        List of parsed email dictionaries
    """
    emails = []

    with IMAPClient(IMAP_HOST) as client:
        logger.info(f"Connecting to IMAP host: {IMAP_HOST}")
        client.select_folder(folder)
        logger.info(f"Selected folder: {folder}")
        message_ids = client.search(search_criteria)
        logger.info(f"Found {len(message_ids)} message(s) matching '{search_criteria}'")
        for msg_id in message_ids:
            logger.info(f"Fetching message ID: {msg_id}")
            raw_data = client.fetch(msg_id)
            parsed = parse_email_message(raw_data)
            parsed['imap_id'] = msg_id  # Keep IMAP ID for later operations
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


def fetch_emails_by_id(message_ids: List[str]) -> List[Dict[str, Any]]:
    """
    Fetch emails by their Message-ID from IMAP.

    Args:
        message_ids: List of Message-IDs to fetch

    Returns:
        List of parsed email dictionaries
    """
    emails = []
    with IMAPClient(IMAP_HOST) as client:
        client.select_folder('INBOX')
        for msg_id in message_ids:
            logger.info(f"Searching for Message-ID: {msg_id}")
            # Search for the message by Message-ID header
            search_criteria = f'HEADER Message-ID "{msg_id}"'
            imap_ids = client.search(search_criteria)
            if not imap_ids:
                logger.warning(f"Email with Message-ID {msg_id} not found")
                continue
            # Fetch the first match (should be unique)
            raw_data = client.fetch(imap_ids[0])
            parsed = parse_email_message(raw_data)
            parsed['imap_id'] = imap_ids[0]
            emails.append(parsed)
    logger.info(f"Fetched {len(emails)} emails by ID")
    return emails


def search_emails_imap(search: 'EmailSearch') -> List[Dict[str, Any]]:
    """
    Search for emails using IMAP search criteria.

    Args:
        search: EmailSearch object with filter criteria

    Returns:
        List of parsed email dictionaries
    """
    emails = []
    # Determine folder to search
    folder = search.folder if search.folder else 'INBOX'

    # Build IMAP search criteria
    criteria_parts = []
    if search.sender:
        criteria_parts.append(f'FROM "{search.sender}"')
    if search.subject_contains:
        criteria_parts.append(f'SUBJECT "{search.subject_contains}"')
    if search.since:
        # Convert ISO date to IMAP date format (DD-Mon-YYYY)
        from datetime import datetime
        date_obj = datetime.fromisoformat(search.since.split('T')[0])
        imap_date = date_obj.strftime('%d-%b-%Y')
        criteria_parts.append(f'SINCE {imap_date}')
    if search.before:
        from datetime import datetime
        date_obj = datetime.fromisoformat(search.before.split('T')[0])
        imap_date = date_obj.strftime('%d-%b-%Y')
        criteria_parts.append(f'BEFORE {imap_date}')
    if search.flags:
        # Add flag filter (SEEN, UNSEEN, FLAGGED, ANSWERED, etc.)
        criteria_parts.append(search.flags)

    if not criteria_parts:
        logger.warning("Empty search criteria - skipping search")
        return emails

    search_criteria = ' '.join(criteria_parts)
    logger.info(f"Searching folder '{folder}' with criteria: {search_criteria}")

    with IMAPClient(IMAP_HOST) as client:
        client.select_folder(folder)
        imap_ids = client.search(search_criteria)
        logger.info(f"Found {len(imap_ids)} matching emails in {folder}")
        # Limit to 20 results to avoid overwhelming context
        for imap_id in imap_ids[:20]:
            raw_data = client.fetch(imap_id)
            parsed = parse_email_message(raw_data)
            parsed['imap_id'] = imap_id
            emails.append(parsed)
    logger.info(f"Fetched {len(emails)} emails from {folder}")
    return emails


def call_llm(
    emails: List[Dict[str, Any]],
    start_notes: List[Dict[str, Any]],
    api_key: str,
    iteration: int = 1,
    working_note: str = "",
    gathered_notes: Optional[List[Dict[str, Any]]] = None,
    gathered_emails: Optional[List[Dict[str, Any]]] = None,
    contents_note: Optional[Dict[str, Any]] = None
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

    Returns:
        Parsed EnvoyResponse
    """
    # Initialize defaults
    if gathered_notes is None:
        gathered_notes = []
    if gathered_emails is None:
        gathered_emails = []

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

        # Iteration info
        messages.append({
            "role": "user",
            "content": f"=== ITERATION {iteration} ===\nThis is iteration {iteration} of processing. Aim to complete within 5 iterations total."
        })

        # Working note from previous iteration (if any)
        if working_note:
            messages.append({
                "role": "user",
                "content": f"=== WORKING NOTE (from previous iteration) ===\n{working_note}"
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

        # Final instruction message
        messages.append({
            "role": "user",
            "content": "Process these emails and provide structured response with your analysis and any actions to take."
        })
        
        response = client.chat.completions.create(
            model="gpt-5.2-chat-latest",  # Updated model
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

def send_email(to: str, subject: str, body: str, in_reply_to: Optional[str] = None):
    """
    Send an email using the mail command.

    Args:
        to: Recipient email address
        subject: Email subject
        body: Email body
        in_reply_to: Optional Message-ID for threading
    """
    # Build mail command
    cmd = ['mail', '-s', subject]
    # Set sender to envoy@critchley.biz
    cmd.extend(['-r', 'envoy@critchley.biz'])
    # Add From header for display
    cmd.extend(['-a', 'From: Envoy <envoy@critchley.biz>'])
    # Add In-Reply-To header if provided
    if in_reply_to:
        cmd.extend(['-a', f'In-Reply-To: {in_reply_to}'])
    cmd.append(to)
    logger.info(f"Sending email to {to} with subject '{subject}'")
    try:
        subprocess.run(cmd, input=body.encode('utf-8'), check=True)
        logger.info("Email sent successfully.")
    except Exception as e:
        logger.exception("Failed to send email")  # PROGRAMMING_RULES: always log stack trace
        raise


def execute_actions(
    response: EnvoyResponse,
    emails: List[Dict[str, Any]],
    original_message_id: str = None,
    iteration_history: Optional[List[Dict[str, Any]]] = None
):
    """
    Execute the actions returned by the LLM.

    Args:
        response: LLM response with actions
        emails: Original email list (for IMAP operations)
        original_message_id: Message-ID of the email being processed
        iteration_history: History of iterations with notes/emails accessed
    """
    original_email = None
    msg_id_map = {email['message_id']: email['imap_id'] for email in emails}
    if original_message_id:
        original_email = next((e for e in emails if e['message_id'] == original_message_id), None)
        if not original_email:
            logger.warning(f"Could not find original email with Message-ID: {original_message_id}")

    # Write notes
    if response.write_notes:
        logger.info(f"Writing {len(response.write_notes)} note(s)...")
    for note_write in response.write_notes:
        try:
            note_value = json.loads(note_write.value)
            result = notes_client.write_doc(note_write.key, note_value)
            logger.info(f"  Wrote note: {note_write.key}")
        except Exception as e:
            logger.exception(f"  Failed to write note {note_write.key}")

    # Send emails (from LLM response)
    if response.send_emails:
        logger.info(f"Sending {len(response.send_emails)} email(s)...")
    for email_out in response.send_emails:
        try:
            # Convert empty string to None for in_reply_to
            reply_to = email_out.in_reply_to if email_out.in_reply_to and email_out.in_reply_to.strip() else None
            send_email(
                to=email_out.to,
                subject=email_out.subject,
                body=email_out.body,
                in_reply_to=reply_to
            )
            logger.info(f"  Sent email to: {email_out.to} with subject '{email_out.subject}'")
        except Exception as e:
            logger.exception(f"  Failed to send email to {email_out.to}")

    # Move emails
    if response.move_emails:
        logger.info(f"Moving {len(response.move_emails)} email(s)...")
    with IMAPClient(IMAP_HOST) as client:
        client.select_folder('INBOX')
        for email_move in response.move_emails:
            if email_move.message_id in msg_id_map:
                imap_id = msg_id_map[email_move.message_id]
                try:
                    client.move_message(imap_id, email_move.folder)
                    logger.info(f"  Moved email {email_move.message_id} to {email_move.folder}")
                except imaplib.IMAP4.error as e:
                    # Move failed - try creating the folder and retrying
                    try:
                        logger.info(f"  Move failed, attempting to create folder '{email_move.folder}'...")
                        client.create_folder(email_move.folder)
                        logger.info(f"  Created folder '{email_move.folder}'")
                        # Retry the move
                        client.move_message(imap_id, email_move.folder)
                        logger.info(f"  Moved email {email_move.message_id} to {email_move.folder}")
                    except Exception as retry_error:
                        logger.exception(f"  Failed to create folder or move email {email_move.message_id}")
                except Exception as e:
                    logger.exception(f"  Failed to move email {email_move.message_id}")
            else:
                logger.warning(f"  Cannot move email {email_move.message_id} - not found in available emails")
        # Delete emails
        if response.delete_emails:
            logger.info(f"Deleting {len(response.delete_emails)} email(s)...")
        for message_id in response.delete_emails:
            if message_id in msg_id_map:
                imap_id = msg_id_map[message_id]
                try:
                    client.delete_message(imap_id)
                    logger.info(f"  Deleted email {message_id}")
                except Exception as e:
                    logger.exception(f"  Failed to delete email {message_id}")
            else:
                logger.warning(f"  Cannot delete email {message_id} - not found in available emails")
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
        # Extract email address from "Name <email>" format if needed
        import re
        original_sender_raw = original_email['from']
        email_match = re.search(r'<(.+?)>', original_sender_raw)
        original_sender = email_match.group(1) if email_match else original_sender_raw

        already_replied = any(email.to == original_sender for email in response.send_emails)

        if not already_replied:
            # No reply was sent, so send confirmation/audit email
            send_confirmation_reply(response, original_email, iteration_history)


# Clean re-add of send_confirmation_reply to remove any hidden/invalid characters
def send_confirmation_reply(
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
            to=original_email['from'],
            subject=reply_subject,
            body=confirmation_body,
            in_reply_to=original_email['message_id']
        )
        logger.info(f"Sent confirmation reply to: {original_email['from']}")
    except Exception as e:
        logger.exception(f"Failed to send confirmation reply to {original_email['from']}")


def send_continuation_email(
    original_email: Dict[str, Any],
    iteration: int,
    working_note: str,
    gathered_notes: List[Dict[str, Any]],
    gathered_emails: List[Dict[str, Any]]
):
    """
    Send a continuation email to resume processing later.

    Args:
        original_email: The original email being processed
        iteration: Current iteration number
        working_note: Working note state
        gathered_notes: Notes gathered so far
        gathered_emails: Emails gathered so far
    """
    # Extract note keys and email Message-IDs
    note_keys = [n['key'] for n in gathered_notes]
    email_ids = [e['message_id'] for e in gathered_emails]

    continuation_data = {
        'type': 'continuation',
        'original_message_id': original_email['message_id'],
        'iteration': iteration,
        'working_note': working_note,
        'gathered_note_keys': note_keys,
        'gathered_email_ids': email_ids
    }

    subject = f"Re: {original_email.get('subject', '(no subject)')}"
    if not subject.startswith('Re: '):
        subject = f"Re: {subject}"

    body = f"""Continuation email for processing.

Original email: {original_email['message_id']}
Iteration: {iteration}

Continuation data (JSON):
{json.dumps(continuation_data, indent=2)}

---
This is an automated continuation email from Envoy.
Processing will resume when this email is processed."""

    try:
        send_email(
            to='envoy@critchley.biz',
            subject=subject,
            body=body,
            in_reply_to=original_email['message_id']
        )
        logger.info(f"Sent continuation email for {original_email['message_id']}")
    except Exception as e:
        logger.exception(f"Failed to send continuation email")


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
    emails = fetch_unread_emails(folder=folder, search_criteria=search_criteria)
    logger.info(f"Found {len(emails)} email(s)")
    if not emails:
        logger.info("No emails found. Exiting.")
        return
        
    # Process each email individually to maintain context and threading
    for email_msg in emails:
        original_message_id = email_msg['message_id']
        logger.info(f"Processing email Message-ID: {original_message_id}")

        # Iteration loop
        iteration = 1
        working_note = ""
        gathered_notes = []
        gathered_emails = []
        iteration_history = []

        while iteration <= max_continuous_iterations:
            logger.info(f"=== Iteration {iteration}/{max_continuous_iterations} ===")

            # Call LLM with current context
            response = call_llm(
                [email_msg],
                start_notes,
                api_key,
                iteration=iteration,
                working_note=working_note,
                gathered_notes=gathered_notes,
                gathered_emails=gathered_emails,
                contents_note=contents_note
            )
            logger.info(f"LLM Response: Status={response.status}")
            logger.info(f"  Reasoning: {response.reasoning}")

            # Log planned actions if gathering
            if response.status == 'gathering':
                if response.add_notes:
                    logger.info(f"  Will request notes: {response.add_notes}")
                if response.add_emails:
                    logger.info(f"  Will request emails by ID: {response.add_emails}")
                if (response.search_emails.sender or response.search_emails.subject_contains or
                    response.search_emails.since or response.search_emails.before or
                    response.search_emails.folder or response.search_emails.flags):
                    search_info = f"folder '{response.search_emails.folder or 'INBOX'}'"
                    if response.search_emails.flags:
                        search_info += f" with flags {response.search_emails.flags}"
                    logger.info(f"  Will search emails in {search_info}")

            # Track iteration info
            notes_in_context = [n['key'] for n in start_notes] + ['CONTENTS']
            if gathered_notes:
                notes_in_context.extend([n['key'] for n in gathered_notes])

            iteration_info = {
                'iteration': iteration,
                'status': response.status,
                'notes_accessed': notes_in_context,
                'emails_in_context': len(gathered_emails)
            }

            if response.status == 'complete':
                logger.info("Status is 'complete' - executing actions...")
                iteration_history.append(iteration_info)
                # Pass all emails (original + gathered) so msg_id_map includes them for move/delete operations
                all_emails = [email_msg] + gathered_emails
                execute_actions(response, all_emails, original_message_id=original_message_id, iteration_history=iteration_history)
                logger.info("Processing complete for email.")
                break

            elif response.status == 'escalate':
                logger.error("Escalation requested - manual intervention needed.")
                iteration_history.append(iteration_info)
                # Optionally: send escalation email to owner here
                break

            elif response.status == 'gathering':
                logger.info("Status is 'gathering' - fetching requested documents...")

                # Log what LLM is requesting
                requests_summary = []
                if response.add_notes:
                    requests_summary.append(f"{len(response.add_notes)} note(s)")
                if response.add_emails:
                    requests_summary.append(f"{len(response.add_emails)} email(s) by ID")
                if (response.search_emails.sender or response.search_emails.subject_contains or
                    response.search_emails.since or response.search_emails.before or response.search_emails.folder):
                    requests_summary.append("email search")
                logger.info(f"  LLM requested: {', '.join(requests_summary) if requests_summary else 'nothing new'}")

                # Fetch requested notes
                if response.add_notes:
                    logger.info(f"  Fetching {len(response.add_notes)} note(s): {response.add_notes}")
                    requested_count = len(response.add_notes)
                    new_notes = fetch_notes(response.add_notes)
                    retrieved_count = len(new_notes)
                    gathered_notes.extend(new_notes)
                    iteration_info['notes_requested'] = response.add_notes
                    if retrieved_count < requested_count:
                        logger.warning(f"  Retrieved {retrieved_count}/{requested_count} notes (some unavailable)")
                    else:
                        logger.info(f"  Retrieved {retrieved_count}/{requested_count} note(s) successfully")

                # Fetch requested emails by Message-ID
                if response.add_emails:
                    logger.info(f"  Fetching {len(response.add_emails)} email(s) by ID: {response.add_emails}")
                    requested_count = len(response.add_emails)
                    new_emails = fetch_emails_by_id(response.add_emails)
                    retrieved_count = len(new_emails)
                    gathered_emails.extend(new_emails)
                    iteration_info['emails_fetched'] = response.add_emails
                    if retrieved_count < requested_count:
                        logger.warning(f"  Retrieved {retrieved_count}/{requested_count} emails (some not found)")
                    else:
                        logger.info(f"  Retrieved {retrieved_count}/{requested_count} email(s) successfully")

                # Search for emails
                if (response.search_emails.sender or response.search_emails.subject_contains or
                    response.search_emails.since or response.search_emails.before or
                    response.search_emails.folder or response.search_emails.flags):
                    search_desc = f"folder='{response.search_emails.folder or 'INBOX'}'"
                    if response.search_emails.flags:
                        search_desc += f" flags={response.search_emails.flags}"
                    if response.search_emails.sender:
                        search_desc += f" sender='{response.search_emails.sender}'"
                    if response.search_emails.subject_contains:
                        search_desc += f" subject contains '{response.search_emails.subject_contains}'"
                    if response.search_emails.since:
                        search_desc += f" since {response.search_emails.since}"
                    if response.search_emails.before:
                        search_desc += f" before {response.search_emails.before}"
                    logger.info(f"  Searching emails: {search_desc}")
                    search_results = search_emails_imap(response.search_emails)
                    gathered_emails.extend(search_results)
                    iteration_info['emails_searched'] = True
                    logger.info(f"  Retrieved {len(search_results)} email(s) from search")

                # Record this iteration
                iteration_history.append(iteration_info)

                # Update working note for next iteration
                working_note = response.working_note

                # Check if we've hit the continuous iteration limit
                if iteration >= max_continuous_iterations:
                    logger.warning(f"Hit max continuous iterations ({max_continuous_iterations}) - sending continuation email")
                    send_continuation_email(
                        original_email=email_msg,
                        iteration=iteration,
                        working_note=working_note,
                        gathered_notes=gathered_notes,
                        gathered_emails=gathered_emails
                    )
                    break

                # Continue to next iteration
                iteration += 1

            else:
                logger.warning(f"Unexpected status: {response.status}")
                break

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
