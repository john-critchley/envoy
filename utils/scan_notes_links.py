#!/usr/bin/env python3
"""
Scan every note in ALL_KEYS, extract all href links from JSONHTL content,
and write results as JSON to stdout.

Pipe into gen_notes_graph.py:
    python3 scan_notes_links.py | python3 gen_notes_graph.py

Output format:
{
  "keys":  ["CONTENTS", "README", ...],          # all keys attempted
  "found": ["CONTENTS", "README", ...],          # keys that returned content
  "links": {
      "CONTENTS": ["envoy", "popit3", ...],      # hrefs found in that note
      ...
  },
  "errors": {"bad-key": "error message", ...}
}
"""

import subprocess, json, sys

# ── Key list (keep in sync with gen_notes_graph.py) ───────────────────────────

ALL_KEYS = """CONTENTS
Future
INFORMATION
INFORMATION/web-tls
INFORMATION/web-tls/CVE-2025-23048
JSONHTL-HTML-converter/code
JSONHTL-HTML-converter/code/dump_notes_from_server
JSONHTL-HTML-converter/code/fetch_all_notes_from_server
JSONHTL-HTML-converter/code/process_server_notes
JSONHTL-HTML-converter/index
JSONHTL-HTML-converter/status
JSONHTL_SPEC
MEMORY
PROGRAMMING_RULES
PROGRAMMING_RULES/error-messages
PROGRAMMING_RULES/exceptions
PROGRAMMING_RULES/main-pattern
PROGRAMMING_RULES/philosophy
PROGRAMMING_RULES/project-documentation
PROGRAMMING_RULES/project-testing
PROGRAMMING_RULES/security-interfaces
PROGRAMMING_RULES/temp-files
README
README/format
README/jsonhtl-para-arrays
README/keys
README/links
README/metadata
README/organization
README/orphaning
README/runnable
README/tools
README/workflow
STATE_OF_PLAY
STATE_OF_PLAY/bom-issue
STATE_OF_PLAY/lookup-tension
STATE_OF_PLAY/planned-indexes
STATE_OF_PLAY/storage
STATE_OF_PLAY/uidl-vs-msgid
Z80-sudoku-challenge/algorithm
Z80-sudoku-challenge/backtracking
Z80-sudoku-challenge/design-doc
Z80-sudoku-challenge/box-validation
Z80-sudoku-challenge/code/candidate-mask-builder
Z80-sudoku-challenge/code/deterministic-fill-loop
Z80-sudoku-challenge/code/register-conventions
Z80-sudoku-challenge/code/single-candidate-from-mask
Z80-sudoku-challenge/column-validation
Z80-sudoku-challenge/design-candidate-mask
Z80-sudoku-challenge/design-overview
Z80-sudoku-challenge/design-row-col-box-scan
Z80-sudoku-challenge/deterministic-core-2
Z80-sudoku-challenge/deterministic-core-3
Z80-sudoku-challenge/deterministic-core-4
Z80-sudoku-challenge/deterministic-core-5
Z80-sudoku-challenge/deterministic-core-6
Z80-sudoku-challenge/deterministic-fill-loop
Z80-sudoku-challenge/deterministic-fill-loop-v2
Z80-sudoku-challenge/hidden-singles-column-pass
Z80-sudoku-challenge/hidden-singles-row-pass
Z80-sudoku-challenge/index
Z80-sudoku-challenge/memory-layout-detail
Z80-sudoku-challenge/memory-map
Z80-sudoku-challenge/register-conventions
Z80-sudoku-challenge/row-validation
Z80-sudoku-challenge/solver-control-structure
Z80-sudoku-challenge/solver-code
Z80-sudoku-challenge/status
Z80/instruction-set
ask
ask/architecture
ask/deployment
ask/design-decisions
ask/integration
ask/jobs
ask/jobs/document-generation
ask/jobs/schema
ask/jobs/workflow
ask/quick-reference
bundles/jsonhtl-html-converter
bundles/pwsafe
envoy
envoy/architecture-summary
envoy/cases
envoy/cases/article-revision-2026-02-28
envoy/cases/code-delivery-failure
envoy/changelog/2026-02-12
envoy/changelog/2026-02-13
envoy/changelog/2026-02-22
envoy/code-overview
envoy/continuation-emails
envoy/cross-thread-matching
envoy/design-phases
envoy/design-phases-v2
envoy/design-spec
envoy/design-supplement
envoy/email-access
envoy/email-organization
envoy/email-rewriting
envoy/email-search-best-practices
envoy/flags-feature
envoy/folder-design
envoy/imap-client
envoy/improvements
envoy/improvements/2026-02-22
envoy/improvements/2026-02-28
envoy/issues
envoy/issues/iteration
envoy/issues/note-encoding
envoy/logging
envoy/mail-delivery-loop
envoy/orchestrator
envoy/sonnet
envoy/start
envoy/states/coding
envoy/states/composing
envoy/states/gathering
envoy/states/summarising
envoy/states/triage
envoy/states/waiting
envoy/states/working
envoy/testing
envoy/todo
envoy/usage-guide
gdata-browser
gdata-server
gdata-server/backup
gdata-server/database
gdata-server/notes
gdata-server/server
gdata-server/server/api
gdata-server/server/design
gdata-server/server/usage
gdata-server/testing
jobs/prospective/sigma-tech-support-emea
jobs/prospective/spread-forward-deployed
jobs/prospective/table
john/pip
john/system-config
johns-cv
memory/envoy
memory/envoy/bugs
memory/envoy/notes-system
memory/envoy/orchestrator
memory/envoy/testing
memory/envoy/webdav
poems
poems/first-to-Kathy
popit3
popit3/admin-tools
popit3/architecture
popit3/code-review
popit3/database
popit3/deployment
popit3/development
popit3/gym-schedule
popit3/job-analysis
popit3/job-api
popit3/jobserve-improvements
popit3/mail-filters
popit3/process-emails
popit3/report-generation
popit3/todo
pwsafe
pwsafe/core
pwsafe/crypto
pwsafe/dev
pwsafe/dev/decisions
pwsafe/dev/lockd-sync
pwsafe/dev/status
pwsafe/dev/testing
pwsafe/fileformat
pwsafe/security_audits
pwsafe/security_audits/2026-02-27-gpt52
pwsafe/security_audits/2026-02-27-o3
pwsafe/security_audits/2026-02-27-self-review
pwsafe/story
pwsafe/story/01-motivation
pwsafe/story/02-architecture
pwsafe/story/03-phases
pwsafe/story/04-lockd
pwsafe/story/05-security
pwsafe/story/06-testing
pwsafe/story/07-ask
pwsafe/transport
pwsafe/transport/file-plugin
pwsafe/transport/ident
pwsafe/transport/plan
pwsafe/transport/test
pwsafe/ui
pwsafe/webdav
pwsafe/writeup/01-introduction-and-context
pwsafe/writeup/02-architecture-and-design
pwsafe/writeup/02-architecture-story
pwsafe/writeup/03-claude-collaboration
pwsafe/writeup/08-conclusion
pwsafe/writeup/draft-v1
pwsafe/writeup/draft-v2
pwsafe/writeup/index
pwsafe/writing-a-plugin
scratch/pwsafe-article-revision-index
scratch/pwsafe-article-writeup-index
scratch/pwsafe-revision-index
scratch/pwsafe-writeup-index
test
test/envoy/first-note
tmp/envoy.json
tmp/envoy_design_spec.json
users/JohnReminders""".strip().splitlines()

# ── JSONHTL href extractor ────────────────────────────────────────────────────

def extract_hrefs(obj):
    """Recursively walk JSONHTL structure and collect all href values."""
    hrefs = []
    if isinstance(obj, dict):
        if "link" in obj and isinstance(obj["link"], dict):
            href = obj["link"].get("href")
            if href:
                hrefs.append(href)
        for v in obj.values():
            hrefs.extend(extract_hrefs(v))
    elif isinstance(obj, list):
        for item in obj:
            hrefs.extend(extract_hrefs(item))
    return hrefs

# ── Scan ──────────────────────────────────────────────────────────────────────

result = {"keys": ALL_KEYS, "found": [], "links": {}, "errors": {}}

for i, key in enumerate(ALL_KEYS):
    r = subprocess.run(["notes", "read", key], capture_output=True, text=True)
    if r.returncode != 0:
        result["errors"][key] = r.stderr.strip()
        print(f"  ERR [{i+1}/{len(ALL_KEYS)}] {key}: {r.stderr.strip()}", file=sys.stderr)
        continue
    try:
        doc = json.loads(r.stdout)
    except json.JSONDecodeError as e:
        result["errors"][key] = f"JSON parse error: {e}"
        print(f"  ERR [{i+1}/{len(ALL_KEYS)}] {key}: JSON parse error", file=sys.stderr)
        continue
    hrefs = extract_hrefs(doc)
    result["found"].append(key)
    result["links"][key] = hrefs
    print(f"  OK  [{i+1}/{len(ALL_KEYS)}] {key}  ({len(hrefs)} links)", file=sys.stderr)

total_links = sum(len(v) for v in result["links"].values())
print(f"\nScanned {len(result['found'])}/{len(ALL_KEYS)} notes, "
      f"{total_links} total hrefs, {len(result['errors'])} errors.",
      file=sys.stderr)

json.dump(result, sys.stdout)
