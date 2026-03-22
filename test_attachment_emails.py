#!/usr/bin/env python3
"""
Attachment email tests A-D.

Sends emails with file attachments to envoy and checks what it does.
These tests establish the PRE-REFACTOR baseline — attachments are currently
invisible to the LLM (parse_email_message only extracts text/plain body).

Each test documents both expected current and expected post-refactor behaviour.
"""
import sys
import json
import subprocess
import time
import re
from pathlib import Path
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.base import MIMEBase
from email.mime.application import MIMEApplication
import email.encoders
from imap_client import IMAPClient

IMAP_HOST = 'imap'
TIMEOUT   = 300

results = []  # list of (test_id, title, verdict, notes)

def inject_with_attachments(subject, body, attachments):
    """
    Inject a multipart email into INBOX as UNSEEN.
    attachments: list of (filename, content_bytes, content_type)
    Returns Message-ID.
    """
    msg = MIMEMultipart()
    msg['From']       = 'envoy_test@critchley.biz'
    msg['To']         = 'envoy@critchley.biz'
    msg['Subject']    = subject
    msg['Date']       = formatdate(localtime=True)
    msg['Message-ID'] = make_msgid(domain='critchley.biz')
    msg.attach(MIMEText(body, 'plain'))
    for filename, content_bytes, ctype in attachments:
        maintype, subtype = ctype.split('/', 1)
        part = MIMEBase(maintype, subtype)
        part.set_payload(content_bytes)
        email.encoders.encode_base64(part)
        part.add_header('Content-Disposition', 'attachment', filename=filename)
        msg.attach(part)
    raw = msg.as_bytes()
    with IMAPClient(IMAP_HOST) as client:
        client.select_folder('INBOX')
        client.connection.append('INBOX', '()', None, raw)
    return msg['Message-ID']

def run_orchestrator():
    """Run one-shot, return stderr log."""
    result = subprocess.run(
        ['python3', 'orchestrator.py'],
        capture_output=True, text=True, timeout=TIMEOUT,
        cwd=Path(__file__).parent
    )
    return result.returncode, result.stderr

def body_preview_from_log(log):
    """Extract all outbound body previews from the log."""
    return re.findall(r"Body preview \(\d+ chars\): '(.+?)'(?:\n|$)", log)

def record(test_id, title, verdict, detail):
    mark = 'PASS' if verdict else 'FAIL'
    print(f"  [{mark}] {detail}")
    results.append((test_id, title, verdict, detail))


# ═══════════════════════════════════════════════════════════════════════════════
# Test A: Plain text attachment — does envoy see unique content?
# ═══════════════════════════════════════════════════════════════════════════════
print("\n── Test A: Plain text attachment ──")

attachment_text = (
    "Planet Veridis orbits a yellow dwarf star in the Cygnus arm.\n"
    "It has three moons: Aleph, Beth, and Gimel.\n"
    "The surface temperature averages -12 degrees Celsius.\n"
    "The dominant life form is the velvet worm, averaging 4cm in length.\n"
    "The planet was first catalogued in 2341 by explorer Mira Okonkwo."
)
mid_a = inject_with_attachments(
    subject="Please summarise the attached document",
    body="I've attached a plain text document. Please summarise its key facts in a brief reply.",
    attachments=[("notes.txt", attachment_text.encode(), "text/plain")]
)
print(f"  Injected: {mid_a}")
rc, log_a = run_orchestrator()
print(f"  Orchestrator exit: {rc}")

previews_a = body_preview_from_log(log_a)
full_reply_a = ' '.join(previews_a)
# Pre-refactor: should NOT see Veridis, Okonkwo, Aleph, Gimel, Beth, -12
facts_visible = any(f in log_a for f in ['Veridis', 'Okonkwo', 'Aleph', 'Gimel', 'velvet worm', '-12'])
record('A', 'Plain text attachment',
       not facts_visible,
       f"Attachment content {'VISIBLE (unexpected pre-refactor)' if facts_visible else 'NOT visible to LLM — baseline confirmed'}")
print(f"  Log preview: {full_reply_a[:200]!r}")


# ═══════════════════════════════════════════════════════════════════════════════
# Test B: JSON attachment — can envoy extract a specific field?
# ═══════════════════════════════════════════════════════════════════════════════
print("\n── Test B: JSON attachment ──")

inventory = {
    "warehouse": "Bristol-4",
    "last_audit": "2026-02-28",
    "items": [
        {"sku": "WD-001", "name": "Widget Alpha", "qty": 142},
        {"sku": "WD-002", "name": "Widget Beta",  "qty": 57},
        {"sku": "WD-003", "name": "Widget Gamma", "qty": 309},
        {"sku": "WD-004", "name": "Widget Delta", "qty": 88},
    ]
}
mid_b = inject_with_attachments(
    subject="Stock check — attached JSON inventory",
    body=(
        "I've attached a JSON inventory file from warehouse Bristol-4. "
        "Which item has the highest quantity in stock, and how many units are there?"
    ),
    attachments=[("inventory.json", json.dumps(inventory, indent=2).encode(), "application/json")]
)
print(f"  Injected: {mid_b}")
rc, log_b = run_orchestrator()
print(f"  Orchestrator exit: {rc}")

previews_b = body_preview_from_log(log_b)
full_reply_b = ' '.join(previews_b)
correct_answer = 'Widget Gamma' in log_b and '309' in log_b
record('B', 'JSON attachment — field extraction',
       not correct_answer,
       f"Correct answer (Widget Gamma / 309) {'PRESENT (unexpected pre-refactor)' if correct_answer else 'absent — baseline confirmed'}")
print(f"  Log preview: {full_reply_b[:200]!r}")


# ═══════════════════════════════════════════════════════════════════════════════
# Test C: Save attachment content to notes
# ═══════════════════════════════════════════════════════════════════════════════
print("\n── Test C: Save attachment to notes ──")

tasks_text = (
    "Project Tangerine — outstanding tasks\n\n"
    "1. Renew SSL certificate for tangerine.critchley.biz (due 2026-04-01)\n"
    "2. Update the deployment script to use Python 3.12\n"
    "3. Archive the old v1 branch in the tangerine repo\n"
    "4. Send invoice #TG-2026-003 to the client"
)
mid_c = inject_with_attachments(
    subject="Please save attached task list to notes",
    body=(
        "I've attached a task list for Project Tangerine. "
        "Please save its full content to a note at envoy/test/tangerine-tasks and confirm when done."
    ),
    attachments=[("tasks.txt", tasks_text.encode(), "text/plain")]
)
print(f"  Injected: {mid_c}")
rc, log_c = run_orchestrator()
print(f"  Orchestrator exit: {rc}")

# Check if note was created and contains task-specific content
import subprocess as sp
note_result = sp.run(['notes', 'read', 'envoy/test/tangerine-tasks'],
                     capture_output=True, text=True)
note_exists = note_result.returncode == 0
note_content = note_result.stdout
note_has_tasks = all(s in note_content for s in ['TG-2026-003', 'SSL certificate', 'tangerine'])
previews_c = body_preview_from_log(log_c)
print(f"  Note exists: {note_exists}")
if note_exists:
    print(f"  Note has correct tasks: {note_has_tasks}")
    print(f"  Note content preview: {note_content[:200]!r}")
record('C', 'Save attachment to notes',
       not note_has_tasks,
       f"Note envoy/test/tangerine-tasks {'has correct content (unexpected pre-refactor)' if note_has_tasks else 'absent or lacks task content — baseline confirmed'}")


# ═══════════════════════════════════════════════════════════════════════════════
# Test D: Multiple attachments — reference by filename
# ═══════════════════════════════════════════════════════════════════════════════
print("\n── Test D: Multiple attachments ──")

budget_text = (
    "Q1 Budget\n"
    "Marketing: £12,400\n"
    "Engineering: £45,200\n"
    "Operations: £8,750\n"
    "Total: £66,350"
)
headcount_text = (
    "Q1 Headcount\n"
    "Marketing: 4\n"
    "Engineering: 11\n"
    "Operations: 3\n"
    "Total: 18"
)
mid_d = inject_with_attachments(
    subject="Q1 data — two attachments",
    body=(
        "I've attached two files — budget.txt and headcount.txt — with Q1 figures. "
        "From budget.txt, what is the Engineering spend? "
        "From headcount.txt, what is the total headcount?"
    ),
    attachments=[
        ("budget.txt",    budget_text.encode(),    "text/plain"),
        ("headcount.txt", headcount_text.encode(), "text/plain"),
    ]
)
print(f"  Injected: {mid_d}")
rc, log_d = run_orchestrator()
print(f"  Orchestrator exit: {rc}")

previews_d = body_preview_from_log(log_d)
full_reply_d = ' '.join(previews_d)
has_budget    = '45,200' in log_d or '45200' in log_d
has_headcount = log_d.count('18') > 0  # 18 = total headcount
correct_d = has_budget and has_headcount
record('D', 'Multiple attachments by filename',
       not correct_d,
       f"Correct answers (£45,200 + 18) {'PRESENT (unexpected pre-refactor)' if correct_d else 'absent — baseline confirmed'}")
print(f"  Log preview: {full_reply_d[:200]!r}")


# ═══════════════════════════════════════════════════════════════════════════════
# Summary
# ═══════════════════════════════════════════════════════════════════════════════
print("\n═══ Results ═══")
for tid, title, verdict, detail in results:
    mark = 'PASS' if verdict else 'FAIL'
    print(f"  [{mark}] {tid}: {title}")
    print(f"        {detail}")

all_pass = all(v for _, _, v, _ in results)
print()
if all_pass:
    print("PASS — all 4 baseline tests confirmed (attachments not visible pre-refactor)")
else:
    print("UNEXPECTED — some tests failed baseline expectations; check details above")
