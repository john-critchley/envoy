#!/usr/bin/env python3
"""
Extract notes reachable from a starting key and render them as HTML files.

Usage:
    python3 dump_notes_html.py <start_key> [output_dir]

    start_key   — note key to start from (e.g. "pwsafe", "CONTENTS")
    output_dir  — directory to write HTML into (default: ./notes_html)

All notes reachable by following hrefs from start_key are fetched and
rendered.  Internal links are rewritten to point to the correct local
.html file.  Links to notes outside the reachable set are rendered as
plain text with the target key shown in brackets.  External http(s)
links pass through unchanged.

Key → filename mapping:  "a/b/c"  →  "a__b__c.html"
"""

import subprocess, json, sys, os
from collections import deque
from pathlib import Path

# ── Helpers ───────────────────────────────────────────────────────────────────

def key_to_fname(key):
    return key.replace("/", "__") + ".html"

def is_external(href):
    return href.startswith("http://") or href.startswith("https://")

def esc(s):
    return str(s).replace("&","&amp;").replace("<","&lt;").replace(">","&gt;").replace('"',"&quot;")

# ── Notes access ──────────────────────────────────────────────────────────────

def notes_read(key):
    r = subprocess.run(["notes", "read", key], capture_output=True, text=True)
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        return None

# ── JSONHTL link extraction ───────────────────────────────────────────────────

def extract_hrefs(obj):
    """Recursively collect all href values from a JSONHTL document."""
    out = []
    if isinstance(obj, dict):
        if "link" in obj and isinstance(obj["link"], dict):
            href = obj["link"].get("href", "")
            if href:
                out.append(href)
        for v in obj.values():
            out.extend(extract_hrefs(v))
    elif isinstance(obj, list):
        for item in obj:
            out.extend(extract_hrefs(item))
    return out

# ── BFS discovery ─────────────────────────────────────────────────────────────

def discover(start_key):
    """Fetch all notes reachable from start_key.  Returns {key: doc}."""
    docs = {}
    queue = deque([start_key])
    seen = {start_key}
    while queue:
        key = queue.popleft()
        print(f"  fetch  {key}", file=sys.stderr)
        doc = notes_read(key)
        if doc is None:
            print(f"  MISS   {key}", file=sys.stderr)
            continue
        docs[key] = doc
        for href in extract_hrefs(doc):
            if not is_external(href) and href not in seen:
                seen.add(href)
                queue.append(href)
    return docs

# ── JSONHTL → HTML rendering ──────────────────────────────────────────────────

def render_inline(item, key_set):
    """Render a single inline JSONHTL element to an HTML string."""
    if isinstance(item, str):
        return esc(item)
    if not isinstance(item, dict):
        return ""
    if "link" in item:
        href = item["link"].get("href", "")
        text = item["link"].get("text", href)
        if is_external(href):
            return f'<a href="{esc(href)}">{esc(text)}</a>'
        if href in key_set:
            return f'<a href="{key_to_fname(href)}">{esc(text)}</a>'
        # Outside extracted set — show text + key annotation
        return f'{esc(text)} <i>[{esc(href)}]</i>'
    if "code" in item:
        code = item["code"]
        if "\n" in code:
            return f"<pre><code>{esc(code)}</code></pre>"
        return f"<code>{esc(code)}</code>"
    if "bold" in item:
        return f"<strong>{esc(item['bold'])}</strong>"
    if "italic" in item:
        return f"<em>{esc(item['italic'])}</em>"
    return ""

def render_block(block, key_set):
    """Render a single JSONHTL block element to an HTML string."""
    if "heading" in block:
        lvl = block["heading"].get("level", 2)
        text = block["heading"].get("text", "")
        return f"<h{lvl}>{esc(text)}</h{lvl}>"
    if "para" in block:
        inner = "".join(render_inline(item, key_set) for item in block["para"])
        return f"<p>{inner}</p>"
    if "pre" in block:
        return f"<pre><code>{esc(block['pre'])}</code></pre>"
    if "code-block" in block:
        return f"<pre><code>{esc(block['code-block'])}</code></pre>"
    if "list" in block:
        lis = []
        for entry in block["list"]:
            if isinstance(entry, list):
                lis.append("<li>" + "".join(render_inline(i, key_set) for i in entry) + "</li>")
            else:
                lis.append("<li>" + render_inline(entry, key_set) + "</li>")
        return "<ul>" + "".join(lis) + "</ul>"
    if "hr" in block:
        return "<hr>"
    return ""

def render_doc(key, doc, key_set):
    title = esc(doc.get("title", key))
    parts = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        f"<head><meta charset=\"UTF-8\"><title>{title}</title></head>",
        "<body>",
        f"<p><small>Key: <code>{esc(key)}</code></small></p>",
    ]
    for block in doc.get("content", []):
        rendered = render_block(block, key_set)
        if rendered:
            parts.append(rendered)
    parts += ["</body>", "</html>"]
    return "\n".join(parts)

# ── Main ──────────────────────────────────────────────────────────────────────

if len(sys.argv) < 2:
    print("Usage: dump_notes_html.py <start_key> [output_dir]", file=sys.stderr)
    sys.exit(1)

start_key  = sys.argv[1]
output_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("notes_html")
output_dir.mkdir(parents=True, exist_ok=True)

print(f"Discovering notes reachable from '{start_key}'...", file=sys.stderr)
docs = discover(start_key)
key_set = set(docs)
print(f"Found {len(docs)} notes.", file=sys.stderr)

for key, doc in docs.items():
    html = render_doc(key, doc, key_set)
    out_path = output_dir / key_to_fname(key)
    out_path.write_text(html, encoding="utf-8")
    print(f"  wrote  {out_path}")

# Write a simple index listing all extracted notes
index_lines = [
    "<!DOCTYPE html>", '<html lang="en">',
    '<head><meta charset="UTF-8"><title>Notes export index</title></head>',
    "<body>",
    f"<h1>Notes export — from <code>{esc(start_key)}</code></h1>",
    f"<p>{len(docs)} notes extracted.</p>",
    "<ul>",
]
for key in sorted(docs):
    index_lines.append(f'  <li><a href="{key_to_fname(key)}">{esc(key)}</a></li>')
index_lines += ["</ul>", "</body>", "</html>"]
(output_dir / "_index.html").write_text("\n".join(index_lines), encoding="utf-8")
print(f"\nDone. {len(docs)} files + _index.html in {output_dir}/")
