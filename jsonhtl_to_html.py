#!/usr/bin/env python3
import os
import json
import argparse
from pathlib import Path
from urllib import request, error

from jsonhtl_renderer import JSONHTLRenderer

# -----------------------------
# Static HTML renderer
# -----------------------------

# Default render_link_href in JSONHTLRenderer already appends '.html'
# for internal links, so no subclass is needed unless behaviour changes.
_renderer = JSONHTLRenderer()


def render_document(doc):
    if not isinstance(doc, dict):
        return ""

    title = _renderer.escape(doc.get("title", "Untitled"))
    content = doc.get("content", [])
    if isinstance(content, str):
        content = [{"para": [content]}]

    body_html = _renderer.render_blocks(content)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="stylesheet" href="/styles.css">
<style>
.bks{{font-family:system-ui,-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;border-collapse:collapse;width:100%}}
.bks th,.bks td{{border:1px solid #ddd;padding:8px;text-align:left}}
.bks tr:nth-child(even){{background:#f9f9f9}}
.bks th{{background:#222;color:#fff}}
.bks caption{{text-align:left;font-weight:600;padding:8px 0;font-size:1.05rem}}
</style>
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

    try:
        with request.urlopen(base_url) as response:
            status = getattr(response, 'status', None)
            if status is not None and status != 200:
                raise RuntimeError(f"HTTP request failed with status {status}")
            raw = response.read()
    except error.URLError as e:
        raise RuntimeError(f"Failed to connect to server: {e}") from e

    try:
        data = json.loads(raw.decode('utf-8'))
    except Exception as e:
        raise RuntimeError(f"Failed to parse JSON response: {e}") from e

    if not isinstance(data, dict):
        raise ValueError("Server response must be a JSON object mapping keys to documents")

    validated = {}
    for key, doc in data.items():
        if not isinstance(key, str) or not key:
            raise ValueError(f"Invalid note key: {key!r}")
        if not isinstance(doc, dict):
            raise ValueError(f"Document for key '{key}' is not an object")
        if not isinstance(doc.get('title'), str):
            raise ValueError(f"Document '{key}' missing valid 'title' string")
        if not isinstance(doc.get('content'), list):
            raise ValueError(f"Document '{key}' missing valid 'content' list")
        validated[key] = doc

    return validated


def process_server_notes(base_url, outdir):
    notes = fetch_all_notes_from_server(base_url)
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

        write_html(outdir, key, render_document(doc))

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
            write_html(outdir, key, render_document(doc))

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
