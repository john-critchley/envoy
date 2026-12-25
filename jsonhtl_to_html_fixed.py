#!/usr/bin/env python3
import os
import json
import argparse
import html
from pathlib import Path
from urllib import request, error

# -----------------------------
# Utilities
# -----------------------------

def escape(text):
    return html.escape(str(text), quote=True)

def normalise_list(value):
    if isinstance(value, list):
        return value
    return [value]

# -----------------------------
# Inline Markdown (class-based)
# -----------------------------

def render_markdown_inline(text):
    text = str(text)
    result = []
    i = 0

    while i < len(text):
        if text.startswith("**", i):
            j = text.find("**", i + 2)
            if j != -1:
                inner = escape(text[i+2:j])
                result.append(f'<span class="md-strong">{inner}</span>')
                i = j + 2
                continue

        if text.startswith("*", i):
            j = text.find("*", i + 1)
            if j != -1:
                inner = escape(text[i+1:j])
                result.append(f'<span class="md-em">{inner}</span>')
                i = j + 1
                continue

        if text.startswith("`", i):
            j = text.find("`", i + 1)
            if j != -1:
                inner = escape(text[i+1:j])
                result.append(f'<span class="md-code">{inner}</span>')
                i = j + 1
                continue

        result.append(escape(text[i]))
        i += 1

    return ''.join(result)


def render_inline(elem):
    if isinstance(elem, str):
        return render_markdown_inline(elem)

    if not isinstance(elem, dict) or len(elem) != 1:
        return ""

    key, value = next(iter(elem.items()))

    if key == "link" and isinstance(value, dict):
        href = str(value.get("href", ""))
        text = str(value.get("text", href))

        if href.startswith("http://") or href.startswith("https://"):
            target = escape(href)
        else:
            target = escape(href + ".html")

        return f'<a href="{target}">{escape(text)}</a>'

    if key == "code":
        return f'<span class="md-code">{escape(value)}</span>'

    return ""

# -----------------------------
# Block Rendering
# -----------------------------

def render_para(content):
    parts = []
    for item in normalise_list(content):
        parts.append(render_inline(item))
    return f'<p>{"".join(parts)}</p>'


def render_heading(value):
    if not isinstance(value, dict):
        return ""

    try:
        level = int(value.get("level", 1))
    except Exception:
        level = 1

    level = max(1, min(6, level))
    text = escape(value.get("text", ""))

    return f'<h{level}>{text}</h{level}>'


def render_codeblock(value):
    if not isinstance(value, dict):
        return ""

    lang = str(value.get("lang", ""))
    body = escape(value.get("body", ""))

    class_attr = f' class="language-{escape(lang)}"' if lang else ""
    return f'<pre><code{class_attr}>{body}</code></pre>'


def render_block(block):
    if not isinstance(block, dict) or len(block) != 1:
        return ""

    key, value = next(iter(block.items()))

    if key == "para":
        return render_para(value)
    if key == "heading":
        return render_heading(value)
    if key == "codeblock":
        return render_codeblock(value)

    return ""

# -----------------------------
# Document Rendering
# -----------------------------

def render_document(doc):
    if not isinstance(doc, dict):
        return ""

    title = escape(doc.get("title", "Untitled"))
    content = doc.get("content", [])

    if isinstance(content, str):
        content = [{"para": [content]}]

    body_parts = []
    for block in content:
        body_parts.append(render_block(block))

    body_html = "\n".join(body_parts)

    return f"""<!DOCTYPE html>
<html lang=\"en\">
<head>
<meta charset=\"utf-8\">
<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">
<title>{title}</title>
<link rel=\"stylesheet\" href=\"/styles.css\">
</head>
<body>
<h1>{title}</h1>
{body_html}
</body>
</html>"""

# -----------------------------
# Server Fetching
# -----------------------------

def fetch_all_notes_from_server(base_url):
    if not isinstance(base_url, str) or not base_url.strip():
        raise ValueError("base_url must be a non-empty string")

    # Step 1: POST {"op": "keys"} to get list of all note keys
    payload = json.dumps({'op': 'keys'}).encode('utf-8')
    keys_req = request.Request(
        base_url,
        data=payload,
        headers={'Content-Type': 'application/json'},
        method='POST',
    )
    try:
        with request.urlopen(keys_req) as response:
            raw = response.read()
    except error.URLError as e:
        raise RuntimeError(f"Failed to get keys from server: {e}") from e

    try:
        keys_data = json.loads(raw.decode('utf-8'))
    except Exception as e:
        raise RuntimeError(f"Failed to parse keys response: {e}") from e

    if not isinstance(keys_data, dict) or 'keys' not in keys_data:
        raise ValueError(f"Unexpected keys response: {keys_data!r}")

    all_keys = [k for k in keys_data['keys'] if k]  # skip empty root key

    # Step 2: GET each key individually
    validated = {}
    for key in all_keys:
        try:
            with request.urlopen(f"{base_url}/{key}") as response:
                raw = response.read()
        except error.URLError as e:
            raise RuntimeError(f"Failed to fetch note '{key}': {e}") from e

        try:
            doc = json.loads(raw.decode('utf-8'))
        except Exception as e:
            raise RuntimeError(f"Failed to parse note '{key}': {e}") from e

        if not isinstance(doc, dict):
            continue  # skip non-JSONHTL notes
        if not isinstance(doc.get('title'), str):
            continue
        if not isinstance(doc.get('content'), list):
            continue
        validated[key] = doc

    return validated


def process_server_notes(base_url, outdir):
    notes = fetch_all_notes_from_server(base_url)

    if not isinstance(notes, dict):
        raise TypeError("Server response must be a dict mapping keys to documents")

    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    for key, doc in notes.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError(f"Invalid note key: {key!r}")
        if key.startswith('/'):
            raise ValueError(f"Note key must not start with '/': {key}")
        if not isinstance(doc, dict):
            raise TypeError(f"Document for key {key!r} is not a dict")
        if 'title' not in doc or 'content' not in doc:
            raise ValueError(f"Document for key {key!r} missing required fields")

        html_text = render_document(doc)
        write_html(outdir, key, html_text)

# -----------------------------
# File Processing
# -----------------------------

def write_html(outdir, key, html_text):
    path = Path(outdir) / (key + ".html")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html_text, encoding="utf-8")


def process_directory(input_dir, outdir):
    for root, _, files in os.walk(input_dir):
        for filename in files:
            if not filename.endswith(".json"):
                continue

            full_path = Path(root) / filename
            rel_path = full_path.relative_to(input_dir)
            key = str(rel_path.with_suffix("")).replace(os.sep, "/")

            with open(full_path, "r", encoding="utf-8") as f:
                doc = json.load(f)

            html_text = render_document(doc)
            write_html(outdir, key, html_text)

# -----------------------------
# Entry Point
# -----------------------------

def main():
    parser = argparse.ArgumentParser(description="Convert JSONHTL notes to static HTML.")
    parser.add_argument("input", nargs='?', help="Input directory containing JSONHTL .json files")
    parser.add_argument("--outdir", default=".", help="Output directory (default: current directory)")
    parser.add_argument("--server", help="Base URL of JSONHTL notes server endpoint")

    args = parser.parse_args()

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    if args.server:
        if args.input:
            raise SystemExit("Cannot specify both input directory and --server.")
        process_server_notes(args.server, outdir)
        return

    if not args.input:
        raise SystemExit("You must specify either an input directory or --server URL.")

    input_dir = Path(args.input)
    if not input_dir.exists() or not input_dir.is_dir():
        raise SystemExit("Input directory does not exist or is not a directory.")

    process_directory(input_dir, outdir)


if __name__ == "__main__":
    main()
