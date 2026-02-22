"""
envoy_schema.py

Pydantic schema for the Envoy LLM response contract.
Used with OpenAI structured outputs via response_format.

All fields are required for OpenAI strict mode compatibility.
The LLM can return empty values for unused fields.
"""

from pydantic import BaseModel, Field, ConfigDict
from typing import List


# Base configuration for all models - ensures additionalProperties: false
class EnvoyBaseModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class NoteWrite(EnvoyBaseModel):
    """A write operation to the notes store."""
    key: str = Field(description="Key in the notes store, e.g. 'projects/envoy/status'")
    value: str = Field(description="JSON string to store at this key (will be parsed as JSON)")


class EmailOut(EnvoyBaseModel):
    """An outgoing email."""
    to: str = Field(description="Recipient email address")
    subject: str = Field(description="Email subject line")
    body: str = Field(description="Email body text")
    in_reply_to: str = Field(
        description="Message-ID of the email this replies to, for threading (empty string if not a reply)"
    )


class EmailMove(EnvoyBaseModel):
    """Move an email to a different IMAP folder."""
    message_id: str = Field(description="Message-ID of the email to move")
    folder: str = Field(description="Destination IMAP folder, e.g. 'Archive'")


class EmailFetch(EnvoyBaseModel):
    """Fetch an email by Message-ID, with a folder hint."""
    message_id: str = Field(description="Message-ID of the email to fetch")
    folder: str = Field(description="IMAP folder where this email is expected (searched first). Empty string to use default search order.")


class EmailSearch(EnvoyBaseModel):
    """Search criteria for finding emails via IMAP. Returns headers only (not body)."""
    folder: str = Field(description="IMAP folder to search (e.g. 'INBOX', 'Done', 'Archive'). Empty string defaults to INBOX.")
    sender: str = Field(description="Filter by sender address (empty string for no filter)")
    subject_contains: str = Field(description="Filter by subject substring (empty string for no filter)")
    since: str = Field(description="Emails since this date ISO format (empty string for no filter)")
    before: str = Field(description="Emails before this date ISO format (empty string for no filter)")
    search_flags: str = Field(description="Space-separated IMAP flags to filter by. Each flag must match. E.g. 'SEEN' (read only), 'UNSEEN' (unread only), 'FLAGGED' (starred), 'UNSEEN FLAGGED' (unread AND starred). Empty string for no flag filter.")


class EnvoyResponse(EnvoyBaseModel):
    """
    Unified response contract for all Envoy LLM calls.
    All fields are required - use empty values for unused fields.
    """

    status: str = Field(
        description=(
            "Current state: "
            "'gathering' = need more documents before deciding, "
            "'complete' = done, execute actions and send confirmation, "
            "'escalate' = cannot handle this, flag to owner"
        )
    )

    # --- Document gathering ---

    add_notes: List[str] = Field(
        description="Note keys to fetch and add to the document set for the next call (empty array if none)"
    )
    add_emails: List[EmailFetch] = Field(
        description="Emails to fetch by Message-ID and add to the document set for the next call (empty array if none)"
    )
    list_folders: bool = Field(
        description="Set to true to request a listing of all IMAP folders (returned in next iteration context)"
    )
    search_emails: List[EmailSearch] = Field(
        description="List of email searches to perform, one per folder. Each search returns headers only (Date, Subject, From, To, CC, Message-ID, In-Reply-To, read/starred status). Use add_emails to fetch full bodies for specific messages. Empty array for no search."
    )
    drop: List[str] = Field(
        description="Keys or Message-IDs to remove from the document set (empty array if none)"
    )

    # --- Actions (executed when status is 'complete') ---

    write_notes: List[NoteWrite] = Field(
        description="Notes to write to the store (empty array if none)"
    )
    send_emails: List[EmailOut] = Field(
        description="Emails to send (empty array if none)"
    )
    move_emails: List[EmailMove] = Field(
        description="Emails to move between IMAP folders (empty array if none)"
    )
    delete_emails: List[str] = Field(
        description="Message-IDs of emails to delete (empty array if none)"
    )
    delete_notes: List[str] = Field(
        description="Note keys to permanently delete from the store (empty array if none). Use this to remove notes entirely, not just clear their contents."
    )

    # --- Control ---

    working_note: str = Field(
        description=(
            "Summary of current understanding and intent. "
            "Carried forward between iterations as orientation context. "
            "Empty string if not needed."
        )
    )
    next_model: str = Field(
        description=(
            "Model tier for the next iteration: 'nano', 'mini', or 'full'. "
            "Only relevant when status is 'gathering'."
        )
    )
    reasoning: str = Field(
        description=(
            "Brief explanation of what was decided and why. "
            "Included in the confirmation email and logged."
        )
    )
