#!/usr/bin/env python3
"""
Deploy notes as HTML to WebDAV staging, then trigger production deploy.

Usage:
    python3 deploy_notes.py [start_key [directory]]

    start_key   — note key to start BFS from (default: "", rendered as index.html)
    directory   — deploy destination (default: "notes"), e.g. "notes", "y/z"

Files are uploaded to  https://webdav.critchley.biz/staging/<directory>/<file>
Deployed via           https://www.critchley.biz/deploy/<directory>/<file>
Available at           https://www.critchley.biz/<directory>/

The staging/ prefix is used for WebDAV writes but omitted from deploy URLs,
matching the pattern used by JobAnalysis and DavidLloyd.

Key → filename mapping:
    ""        →  index.html
    "a/b/c"   →  a__b__c.html

Stale files already in the remote directory are deleted before uploading.
"""

import io, json, netrc, os, sys
from collections import deque

import httpx
import webdav4.client

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from jsonhtl_renderer import JSONHTLRenderer

NOTES_URL   = os.getenv("NOTES_URL", "http://127.0.0.1:8021")
WEBDAV_HOST = "webdav.critchley.biz"
DEPLOY_BASE  = "https://www.critchley.biz/deploy"

# ── Helpers ───────────────────────────────────────────────────────────────────

def key_to_fname(key):
    return "index.html" if key == "" else key.replace("/", "__") + ".html"

def is_external(href):
    return href.startswith("http://") or href.startswith("https://")

def esc(s):
    return str(s).replace("&","&amp;").replace("<","&lt;").replace(">","&gt;").replace('"',"&quot;")

# ── Notes access ──────────────────────────────────────────────────────────────

def notes_read(key, http_client):
    url = f"{NOTES_URL}/" if key == "" else f"{NOTES_URL}/{key}"
    try:
        r = http_client.get(url)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()
    except Exception:
        return None

# ── JSONHTL link extraction ───────────────────────────────────────────────────

def _looks_like_note_path(s):
    return isinstance(s, str) and '/' in s and ' ' not in s and '://' not in s

def extract_hrefs(obj):
    out = []
    if isinstance(obj, dict):
        if "link" in obj and isinstance(obj["link"], dict):
            href = obj["link"].get("href", "")
            if href:
                out.append(href)
        # List block: extract path-like string values from item dicts
        if "list" in obj and isinstance(obj["list"], dict):
            for item in obj["list"].get("items", []):
                if isinstance(item, dict):
                    for v in item.values():
                        if _looks_like_note_path(v):
                            out.append(v)
        for v in obj.values():
            out.extend(extract_hrefs(v))
    elif isinstance(obj, list):
        for item in obj:
            out.extend(extract_hrefs(item))
    return out

# ── BFS discovery ─────────────────────────────────────────────────────────────

def discover(start_key, http_client):
    docs = {}
    queue = deque([start_key])
    seen = {start_key}
    while queue:
        key = queue.popleft()
        print(f"  fetch  {key!r}", file=sys.stderr)
        doc = notes_read(key, http_client)
        if doc is None:
            print(f"  MISS   {key!r}", file=sys.stderr)
            continue
        docs[key] = doc
        for href in extract_hrefs(doc):
            if not is_external(href) and href not in seen:
                seen.add(href)
                queue.append(href)
    return docs

# ── JSONHTL → HTML rendering ──────────────────────────────────────────────────

class DeployRenderer(JSONHTLRenderer):
    """JSONHTLRenderer subclass for deploy_notes: resolves internal links
    against the discovered key_set and marks missing links visually."""

    def __init__(self, key_set):
        self.key_set = key_set

    def render_link(self, link):
        if not isinstance(link, dict):
            href = str(link)
            text = href
        else:
            href = link.get("href", "")
            text = link.get("text", href)
        if is_external(href):
            return f'<a href="{esc(href)}">{esc(text)}</a>'
        if href in self.key_set:
            return f'<a href="{key_to_fname(href)}">{esc(text)}</a>'
        return f'{esc(text)} <i>[{esc(href)}]</i>'

    def render_codeblock(self, codeblock):
        if isinstance(codeblock, dict):
            code = codeblock.get("body") or codeblock.get("text", "")
            return f"<pre><code>{esc(code)}</code></pre>"
        return f"<pre><code>{esc(str(codeblock))}</code></pre>"


def render_doc(key, doc, key_set):
    renderer = DeployRenderer(key_set)
    title = esc(doc.get("title", key or "Index"))
    key_label = esc(key) if key else "(root)"
    parts = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        f'<head><meta charset="UTF-8"><title>{title}</title></head>',
        "<body>",
        f"<p><small>Key: <code>{key_label}</code></small></p>",
        renderer.render_blocks(doc.get("content", [])),
        "</body>",
        "</html>",
    ]
    return "\n".join(parts)

# ── WebDAV helpers ────────────────────────────────────────────────────────────

def ensure_dirs(client, directory):
    """Create the directory and any missing parents on WebDAV."""
    parts = directory.strip("/").split("/")
    for i in range(1, len(parts) + 1):
        path = "/" + "/".join(parts[:i])
        try:
            client.mkdir(path)
            print(f"  mkdir  {path}", file=sys.stderr)
        except Exception:
            pass  # already exists is fine

def list_remote_files(client, directory):
    """Return set of filenames (not dirs) currently in the remote directory."""
    try:
        items = client.ls("/" + directory.strip("/"), detail=True)
        return {
            item["name"].rstrip("/").rsplit("/", 1)[-1]
            for item in items
            if item.get("type") != "directory"
        }
    except Exception:
        return set()

# ── Main ──────────────────────────────────────────────────────────────────────

start_key = sys.argv[1] if len(sys.argv) > 1 else ""
directory  = sys.argv[2].strip("/") if len(sys.argv) > 2 else "notes"
staging    = f"staging/{directory}"

creds  = netrc.netrc().authenticators(WEBDAV_HOST)
webdav = webdav4.client.Client(f"https://{WEBDAV_HOST}", auth=(creds[0], creds[2]))
http   = httpx.Client(follow_redirects=True, timeout=30)

# Discover
print(f"Discovering notes from {start_key!r} ...", file=sys.stderr)
docs    = discover(start_key, http)
key_set = set(docs)
print(f"Found {len(docs)} notes.", file=sys.stderr)

# Ensure remote staging directory tree exists
ensure_dirs(webdav, staging)

# Delete stale remote files
new_fnames = {key_to_fname(k) for k in docs} | {"_index.html"}
existing   = list_remote_files(webdav, staging)
for fname in sorted(existing - new_fnames):
    try:
        webdav.remove(f"/{staging}/{fname}")
        print(f"  delete {fname}", file=sys.stderr)
    except Exception as e:
        print(f"  DEL ERR {fname}: {e}", file=sys.stderr)

# Upload and deploy each note
for key, doc in docs.items():
    html  = render_doc(key, doc, key_set)
    fname = key_to_fname(key)
    webdav.upload_fileobj(io.BytesIO(html.encode()), f"/{staging}/{fname}", overwrite=True)
    r = http.get(f"{DEPLOY_BASE}/{directory}/{fname}")
    print(f"  {r.status_code}  {fname}")

# Upload and deploy _index.html
index_lines = [
    "<!DOCTYPE html>", '<html lang="en">',
    '<head><meta charset="UTF-8"><title>Notes index</title></head>',
    "<body>",
    f"<h1>Notes — from <code>{esc(start_key or '(root)')}</code></h1>",
    f"<p>{len(docs)} notes.</p>",
    "<ul>",
]
for key in sorted(docs):
    index_lines.append(f'  <li><a href="{key_to_fname(key)}">{esc(key or "index")}</a></li>')
index_lines += ["</ul>", "</body>", "</html>"]
index_html = "\n".join(index_lines).encode()
webdav.upload_fileobj(io.BytesIO(index_html), f"/{staging}/_index.html", overwrite=True)
r = http.get(f"{DEPLOY_BASE}/{directory}/_index.html")
print(f"  {r.status_code}  _index.html")

print(f"\nDone. {len(docs)} notes + _index.html → https://www.critchley.biz/{directory}/")
