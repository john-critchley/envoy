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


def fetch_unread_emails() -> List[Dict[str, Any]]:
    """
    Fetch all unread emails from INBOX.
    
    Returns:
        List of parsed email dictionaries
    """
    emails = []
    
    with IMAPClient(IMAP_HOST) as client:
        logger.info(f"Connecting to IMAP host: {IMAP_HOST}")
        client.select_folder('INBOX')
        logger.info("Selected INBOX")
        message_ids = client.search('UNSEEN')
        logger.info(f"Found {len(message_ids)} unread message(s)")
        for msg_id in message_ids:
            logger.info(f"Fetching message ID: {msg_id}")
            raw_data = client.fetch(msg_id)
            parsed = parse_email_message(raw_data)
            parsed['imap_id'] = msg_id  # Keep IMAP ID for later operations
            emails.append(parsed)
    logger.info(f"Total unread emails fetched: {len(emails)}")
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

def call_llm(emails: List[Dict[str, Any]], start_note: Dict[str, Any], api_key: str) -> EnvoyResponse:
    """
    Call OpenAI with structured output using separate messages.

    Args:
        emails: List of parsed email messages
        start_note: The start note document
        api_key: OpenAI API key

    Returns:
        Parsed EnvoyResponse
    """
    logger.info("Calling OpenAI LLM...")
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
        
        # Start note as separate message
        messages.append({
            "role": "user",
            "content": f"=== INITIAL CONTEXT ===\n{json.dumps(start_note, indent=2)}"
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


def execute_actions(response: EnvoyResponse, emails: List[Dict[str, Any]], original_message_id: str = None):
    """
    Execute the actions returned by the LLM.
    
    Args:
        response: LLM response with actions
        emails: Original email list (for IMAP operations)
        original_message_id: Message-ID of the email being processed
    """
    original_email = None
    msg_id_map = {email['message_id']: email['imap_id'] for email in emails}
    if original_message_id:
        original_email = next((e for e in emails if e['message_id'] == original_message_id), None)
        if not original_email:
            logger.warning(f"Could not find original email with Message-ID: {original_message_id}")

    # Write notes
    for note_write in response.write_notes:
        try:
            note_value = json.loads(note_write.value)
            logger.info(f"Writing note to key: {note_write.key}")
            result = notes_client.write_doc(note_write.key, note_value)
            logger.info(f"Write note result: {result}")
        except Exception as e:
            logger.exception(f"Failed to write note {note_write.key}")

    # Send emails (from LLM response)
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
            logger.info(f"Sent email to: {email_out.to}")
        except Exception as e:
            logger.exception(f"Failed to send email to {email_out.to}")

    # Move emails
    with IMAPClient(IMAP_HOST) as client:
        client.select_folder('INBOX')
        for email_move in response.move_emails:
            if email_move.message_id in msg_id_map:
                imap_id = msg_id_map[email_move.message_id]
                try:
                    client.move_message(imap_id, email_move.folder)
                    logger.info(f"Moved email {email_move.message_id} to {email_move.folder}")
                except imaplib.IMAP4.error as e:
                    # Move failed - try creating the folder and retrying
                    try:
                        logger.info(f"Move failed, attempting to create folder '{email_move.folder}'...")
                        client.create_folder(email_move.folder)
                        logger.info(f"Created folder '{email_move.folder}'")
                        # Retry the move
                        client.move_message(imap_id, email_move.folder)
                        logger.info(f"Moved email {email_move.message_id} to {email_move.folder}")
                    except Exception as retry_error:
                        logger.exception(f"Failed to create folder or move email {email_move.message_id}")
                except Exception as e:
                    logger.exception(f"Failed to move email {email_move.message_id}")
        # Delete emails
        for message_id in response.delete_emails:
            if message_id in msg_id_map:
                imap_id = msg_id_map[message_id]
                try:
                    client.delete_message(imap_id)
                    logger.info(f"Deleted email {message_id}")
                except Exception as e:
                    logger.exception(f"Failed to delete email {message_id}")
        # Expunge if we deleted anything
        if response.delete_emails:
            try:
                client.expunge()
                logger.info("Expunged deleted emails.")
            except Exception as e:
                logger.exception("Failed to expunge")

    # Send confirmation reply to original sender if appropriate
    if original_email and response.status == 'complete':
        send_confirmation_reply(response, original_email)


# Clean re-add of send_confirmation_reply to remove any hidden/invalid characters
def send_confirmation_reply(response: EnvoyResponse, original_email: Dict[str, Any]):
    """
    Send a confirmation reply to the original sender with action summary.
    
    Args:
        response: LLM response with actions taken
        original_email: Original email that triggered processing
    """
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

    confirmation_body = f"""Processed your email: {original_subject}\n\nActions taken:\n{chr(10).join(actions_summary)}\n\nReasoning: {response.reasoning}\n\n---\nThis is an automated response from Envoy.\nOriginal Message-ID: {original_email['message_id']}"""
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


def main(api_key: Optional[str] = None):
    """
    Main orchestrator entry point.
    
    Args:
        api_key: OpenAI API key (defaults to OPENAI_API_KEY env var)
    """
    # Get API key
    if api_key is None:
        api_key = os.getenv('OPENAI_API_KEY')
    
    if not api_key:
        logger.error("OpenAI API key required. Set OPENAI_API_KEY or pass as argument.")
        raise ValueError("OpenAI API key required. Set OPENAI_API_KEY or pass as argument.")
    
    logger.info("=== Envoy Orchestrator ===")
    start_note = load_start_note()
    emails = fetch_unread_emails()
    logger.info(f"Found {len(emails)} unread email(s)")
    if not emails:
        logger.info("No unread emails. Exiting.")
        return
        
    # Process each email individually to maintain context and threading
    for email_msg in emails:
        original_message_id = email_msg['message_id']
        logger.info(f"Processing email Message-ID: {original_message_id}")
        
        # Call LLM with separate message objects (not concatenated string)
        response = call_llm([email_msg], start_note, api_key)
        logger.info(f"LLM Response: Status={response.status}, Reasoning={response.reasoning}")
        
        if response.status == 'complete':
            logger.info("Executing actions...")
            execute_actions(response, [email_msg], original_message_id=original_message_id)
            logger.info("Processing complete for email.")
        elif response.status == 'escalate':
            logger.error("Escalation requested - manual intervention needed.")
            # Optionally: send escalation email to owner here
        else:
            logger.warning(f"Unexpected status: {response.status}")

if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        logger.exception("Fatal error in main")  # PROGRAMMING_RULES: always log stack trace
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)  # PROGRAMMING_RULES: exit nonzero on error
