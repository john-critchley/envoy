"""
envoy_schema.py

Pydantic schema for the Envoy LLM response contract.
Used with OpenAI structured outputs via response_format.

All fields are required for OpenAI strict mode compatibility.
The LLM can return empty values for unused fields.
"""

from pydantic import BaseModel, Field, ConfigDict
from typing import List, Optional


# Base configuration for all models - ensures additionalProperties: false
class EnvoyBaseModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class NoteWrite(EnvoyBaseModel):
    """A write operation to the notes store."""
    key: str = Field(description="Key in the notes store, e.g. 'projects/envoy/status'")
    value: str = Field(description="JSON string to store at this key (will be parsed as JSON)")


class PatchNotesAction(EnvoyBaseModel):
    """A block-level patch operation on a JSONHTL note. Prefer over write_notes for targeted edits."""
    key: str = Field(description="Note key to patch")
    op: str = Field(
        description=(
            "Operation: "
            "'append_block' — add a block to the end of content; "
            "'insert_block' — insert a block before position N; "
            "'replace_block' — replace the block at position N; "
            "'delete_block' — remove the block at position N; "
            "'patch_meta' — update metadata fields (title, version, updated) without touching content."
        )
    )
    block: Optional[str] = Field(
        description="JSONHTL block as a JSON string for append_block, insert_block, replace_block. Null for other ops. E.g. '{\"para\": [\"text\"]}'."
    )
    index: Optional[int] = Field(
        description="0-based block index for insert_block, replace_block, delete_block. Null for other ops."
    )
    fields: Optional[str] = Field(
        description="Metadata fields as a JSON string for patch_meta. E.g. '{\"version\": 5, \"updated\": \"2026-03-24\"}'. Null for other ops."
    )


class AttachmentOut(EnvoyBaseModel):
    """A file to attach to an outgoing email."""
    filename: str = Field(
        description="Filename for the attachment, e.g. 'report.md', 'data.csv', 'fix.py'"
    )
    content: str = Field(
        description="Text content of the attachment. Must be valid UTF-8 text."
    )
    content_type: str = Field(
        description=(
            "MIME content type. Must be a text/* type or application/json. "
            "Examples: 'text/plain', 'text/csv', 'text/x-python', 'text/markdown', "
            "'text/html', 'application/json'. Default to 'text/plain' when in doubt."
        )
    )


class EmailOut(EnvoyBaseModel):
    """An outgoing email."""
    to: str = Field(description="Recipient email address")
    subject: str = Field(description="Email subject line")
    body: str = Field(description="Email body text")
    in_reply_to: str = Field(
        description="Message-ID of the email this replies to, for threading (empty string if not a reply)"
    )
    attachments: List[AttachmentOut] = Field(
        description=(
            "Files to attach to this email. Each must have a filename, text content, and content_type. "
            "Use for reports, code files, CSV data, or any output too long or structured to inline. "
            "Keep the email body as a brief cover note when attaching. "
            "Empty list if no attachments."
        )
    )


class EmailMove(EnvoyBaseModel):
    """Move an email to a different IMAP folder."""
    message_id: str = Field(description="Message-ID of the email to move")
    folder: str = Field(description="Destination IMAP folder, e.g. 'Archive'")


class EmailFetch(EnvoyBaseModel):
    """Fetch an email by Message-ID, with a folder hint."""
    message_id: str = Field(description="Message-ID of the email to fetch")
    folder: str = Field(description="IMAP folder where this email is expected (searched first). Empty string to use default search order.")


class AttachmentFetch(EnvoyBaseModel):
    """Request to fetch attachment content from an email already in context."""
    email_ref: str = Field(description="Quick-ID of the email containing the attachment (e.g. '#1')")
    filename: str = Field(description="Filename of the attachment to fetch")
    attachment_index: Optional[int] = Field(
        description=(
            "1-based index of the attachment as shown in the listing [N]. "
            "Use when the email has duplicate filenames to specify which one. "
            "If omitted, the first attachment matching the filename is returned."
        )
    )


class EmailSearch(EnvoyBaseModel):
    """Search criteria for finding emails via IMAP. Returns headers only (not body)."""
    folder: str = Field(description="IMAP folder to search (e.g. 'INBOX', 'Done', 'Archive'). Empty string defaults to INBOX.")
    sender: str = Field(description="Filter by sender address (empty string for no filter)")
    subject_contains: str = Field(description="Filter by subject substring (empty string for no filter)")
    since: str = Field(description="Emails since this date ISO format (empty string for no filter)")
    before: str = Field(description="Emails before this date ISO format (empty string for no filter)")
    search_flags: str = Field(description="Space-separated IMAP flags to filter by. Each flag must match. E.g. 'SEEN' (read only), 'UNSEEN' (unread only), 'FLAGGED' (starred), 'UNSEEN FLAGGED' (unread AND starred). Empty string for no flag filter.")


# Non-terminal phases continue to the next iteration.
# Terminal phases stop processing after dispatching actions.
# NON_TERMINAL_PHASES is the hardcoded fallback; the orchestrator loads the
# authoritative list from envoy/states/index at startup via load_phase_registry().
NON_TERMINAL_PHASES = {'inbox_scan', 'triage', 'gathering', 'summarising', 'working', 'coding', 'composing', 'waiting'}
TERMINAL_PHASES = {'complete', 'escalate'}
ALL_PHASES = NON_TERMINAL_PHASES | TERMINAL_PHASES

# The 'waiting' phase is non-terminal in that the task continues (via auto-continuation),
# but it stops the current run after dispatching emails and sending a continuation email.
WAITING_PHASE = 'waiting'


class JobRequest(EnvoyBaseModel):
    """A shell job proposed for another host; see jex_action.py."""
    host: str
    user: str
    script: str


class EnvoyResponse(EnvoyBaseModel):
    """
    Unified response contract for all Envoy LLM calls.
    All fields are required - use empty values for unused fields.
    """

    status: str = Field(
        description=(
            "Current processing phase. Non-terminal phases continue to the next iteration; "
            "terminal phases stop after dispatching actions. Each phase auto-loads its "
            "envoy/states/{phase} instruction note. "
            "\n"
            "NON-TERMINAL phases:\n"
            "  'inbox_scan' = Multi-message inbox drain scan: inspect unread headers,\n"
            "                  group related messages, and prepare a drain session context.\n"
            "  'triage'      = First pass: read the email, understand sender and intent, decide\n"
            "                  what type of task this is and which phase to enter next.\n"
            "                  Do not send emails yet.\n"
            "  'gathering'   = Load context: fetch notes, search emails, retrieve reference material.\n"
            "                  Emails advisory: external agent calls and clarifying questions OK;\n"
            "                  final replies belong in composing.\n"
            "  'summarising' = Condense loaded material into scratch/ notes, drop originals from\n"
            "                  context. Do not send emails.\n"
            "  'working'     = General processing: analysis, research, writing. write_notes heavily.\n"
            "                  Progress-update emails to user are acceptable.\n"
            "  'coding'      = Code-writing: load existing code first, implement one routine per\n"
            "                  iteration. Verify logic before moving on.\n"
            "  'composing'   = Prepare outbound emails. Primary email-sending phase.\n"
            "  'waiting'     = Voluntarily park: dispatches send_emails immediately, sends a\n"
            "                  continuation email, then stops this run. Use when awaiting a reply\n"
            "                  from user or external agent before continuing.\n"
            "\n"
            "TERMINAL phases:\n"
            "  'complete'    = All work done. Dispatches all remaining actions and stops.\n"
            "  'escalate'    = Cannot handle this. Flags for human intervention and stops.\n"
            "\n"
            "send_emails, write_notes, and delete_notes are dispatched on ALL phases.\n"
            "move_emails and delete_emails are dispatched on complete and escalate only."
        )
    )

    # --- Document gathering ---

    add_notes: List[str] = Field(
        description="Note keys to fetch and add to the document set for the next call (empty array if none)"
    )
    list_notes: bool = Field(
        description=(
            "Set to true to list every key in the notes store. The complete key list is returned "
            "in the next iteration; then use add_notes to fetch relevant notes in manageable batches."
        )
    )
    add_emails: List[EmailFetch] = Field(
        description="Emails to fetch by Message-ID and add to the document set for the next call (empty array if none)"
    )
    add_attachments: List[AttachmentFetch] = Field(
        description=(
            "Attachment content to fetch from emails already in context. "
            "Each entry specifies the email Quick-ID (e.g. '#1') and attachment filename. "
            "Fetched content is decoded to text and added to context for the next iteration. "
            "Only text-decodable types are supported (text/*, application/json). "
            "Empty array if none."
        )
    )
    list_folders: bool = Field(
        description="Set to true to request a listing of all IMAP folders (returned in next iteration context)"
    )
    search_emails: List[EmailSearch] = Field(
        description="List of email searches to perform, one per folder. Each search returns headers only (Date, Subject, From, To, CC, Message-ID, In-Reply-To, read/starred status). Use add_emails to fetch full bodies for specific messages. Empty array for no search."
    )
    drop: List[str] = Field(
        description=(
            "Already-loaded note keys or email Message-IDs to remove from subsequent context. "
            "Use after finishing a batch during large audits. Empty array if none."
        )
    )

    # --- Actions (dispatched immediately on every phase) ---

    write_notes: List[NoteWrite] = Field(
        description="Notes to write to the store. Executed immediately on every phase. Use for new notes or full rewrites."
    )
    patch_notes: List[PatchNotesAction] = Field(
        description=(
            "Block-level patch operations on existing notes. Executed immediately on every phase. "
            "Prefer over write_notes for targeted edits (marking items done, appending entries, correcting a single block). "
            "Use write_notes for new notes or when restructuring. Empty list if no patches."
        )
    )
    send_emails: List[EmailOut] = Field(
        description=(
            "Emails to send. Dispatched immediately on every phase. "
            "On 'waiting': these are sent before the continuation email is issued and the run stops. "
            "Use this for progress updates, clarifying questions, external agent calls, or final replies."
        )
    )

    run_jobs: List[JobRequest] = Field(default_factory=list)  # only offered when jex is on

    # --- Actions (dispatched on complete/escalate only) ---

    move_emails: List[EmailMove] = Field(
        description="Emails to move between IMAP folders. Executed on complete and escalate only (empty array if none)."
    )
    delete_emails: List[str] = Field(
        description="Message-IDs of emails to delete. Executed on complete and escalate only (empty array if none)."
    )
    delete_notes: List[str] = Field(
        description="Note keys to permanently delete. Executed immediately on every phase."
    )

    # --- Context bundle ---

    bundle_key: str = Field(
        description=(
            "Key of the context bundle note for this thread (e.g. 'bundles/z80-sudoku'). "
            "The bundle note lists notes to auto-load on each iteration for this task. "
            "Set this on the first iteration when you identify the topic; the orchestrator "
            "carries it forward automatically. Empty string if no bundle applies."
        )
    )

    # --- Control ---

    working_note: str = Field(
        description=(
            "Summary of current understanding and intent. "
            "Carried forward between iterations as orientation context. "
            "Empty string if not needed."
        )
    )
    reasoning: str = Field(
        description=(
            "Brief explanation of what was decided and why. "
            "Included in the confirmation email and logged."
        )
    )
