#!/usr/bin/env python3
"""
Generate a D3 force-directed graph of the notes system, uploaded via webdav4.

Run standalone (tree structure only):
    python3 gen_notes_graph.py

Run with cross-links (pipe from scanner):
    python3 scan_notes_links.py | python3 gen_notes_graph.py
"""

import io, json, netrc, sys
import webdav4.client

WEBDAV_HOST = "webdav.critchley.biz"
REMOTE_PATH = "/AI/notes-graph.html"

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

# ── Colour / group assignment ────────────────────────────────────────────────

GROUP_COLORS = {
    "envoy":             "#e07820",
    "memory":            "#c0622c",
    "pwsafe":            "#2e8b3c",
    "popit3":            "#00897b",
    "ask":               "#1565c0",
    "gdata":             "#546e7a",
    "README":            "#558b2f",
    "PROGRAMMING_RULES": "#6a1b9a",
    "STATE_OF_PLAY":     "#0277bd",
    "INFORMATION":       "#0288d1",
    "CONTENTS":          "#c62828",
    "Z80":               "#4a148c",
    "JSONHTL":           "#880e4f",
    "misc":              "#78909c",
}

MISC_ROOTS = {"scratch", "tmp", "test", "bundles", "jobs", "john", "users",
              "poems", "johns-cv", "JSONHTL_SPEC", "Future", "MEMORY"}
GDATA_ROOTS = {"gdata-server", "gdata-browser"}

def get_group(key):
    seg = key.split("/")[0]
    if seg in MISC_ROOTS:          return "misc"
    if seg in GDATA_ROOTS:         return "gdata"
    if seg in ("Z80",):            return "Z80"
    if seg.startswith("JSONHTL-"): return "JSONHTL"
    if seg == "memory":            return "memory"
    return seg if seg in GROUP_COLORS else "misc"

def get_color(key):
    return GROUP_COLORS.get(get_group(key), "#78909c")

# ── Build nodes & tree edges ─────────────────────────────────────────────────

key_set = set(ALL_KEYS)
nodes, links = [], []

for key in ALL_KEYS:
    nodes.append({
        "id":    key,
        "label": key.split("/")[-1],
        "group": get_group(key),
        "color": get_color(key),
        "depth": key.count("/"),
    })

def nearest_ancestor(key, key_set):
    """Walk up the key hierarchy until we find an existing ancestor, or CONTENTS."""
    parts = key.split("/")
    for i in range(len(parts) - 1, 0, -1):
        candidate = "/".join(parts[:i])
        if candidate in key_set:
            return candidate
    return "CONTENTS"

for key in ALL_KEYS:
    parts = key.split("/")
    if len(parts) > 1:
        links.append({"source": nearest_ancestor(key, key_set), "target": key})
    elif key != "CONTENTS":
        links.append({"source": "CONTENTS", "target": key})

# ── Cross-links from stdin ────────────────────────────────────────────────────

tree_pairs = {(e["source"], e["target"]) for e in links}
xlinks = []

if not sys.stdin.isatty():
    scan = json.load(sys.stdin)
    seen_xlinks = set()
    for src, hrefs in scan["links"].items():
        if src not in key_set:
            continue
        for href in hrefs:
            if href not in key_set:
                continue          # external or unknown target
            if href == src:
                continue          # self-link
            pair = (src, href)
            if pair in tree_pairs:
                continue          # already a tree edge
            if pair in seen_xlinks:
                continue          # deduplicate
            seen_xlinks.add(pair)
            xlinks.append({"source": src, "target": href})
    print(f"Cross-links loaded: {len(xlinks)}", file=sys.stderr)
else:
    print("No stdin — tree structure only. Pipe scan_notes_links.py to add cross-links.",
          file=sys.stderr)

nodes_json  = json.dumps(nodes)
links_json  = json.dumps(links)
xlinks_json = json.dumps(xlinks)

legend_groups = sorted(set(n["group"] for n in nodes))
legend_html = "\n".join(
    f'<span class="leg-item"><span class="leg-dot" style="background:{GROUP_COLORS.get(g,"#78909c")}"></span>{g}</span>'
    for g in legend_groups
)

# ── HTML ──────────────────────────────────────────────────────────────────────

html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>Notes System — Graph Map</title>
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ background: #1a1a2e; color: #eee; font-family: Georgia, serif; overflow: hidden; }}
  #header {{
    position: fixed; top: 0; left: 0; right: 0; z-index: 10;
    background: rgba(20,20,40,0.92); padding: 8px 16px;
    display: flex; align-items: center; gap: 16px;
    border-bottom: 1px solid #444; backdrop-filter: blur(4px);
  }}
  #header h1 {{ font-size: 16px; color: #ddd; white-space: nowrap; }}
  #header .count {{ font-size: 12px; color: #888; white-space: nowrap; }}
  #legend {{ display: flex; flex-wrap: wrap; gap: 5px 12px; font-size: 11px; }}
  .leg-item {{ display: flex; align-items: center; gap: 4px; color: #bbb; }}
  .leg-dot  {{ width: 10px; height: 10px; border-radius: 50%; flex-shrink: 0; }}
  #controls {{ margin-left: auto; display: flex; gap: 8px; flex-shrink: 0; }}
  #controls button {{
    background: #333; border: 1px solid #555; color: #ccc;
    padding: 4px 10px; border-radius: 4px; cursor: pointer; font-size: 12px;
  }}
  #controls button:hover {{ background: #444; }}
  #svg-container {{ width: 100vw; height: 100vh; padding-top: 52px; }}
  svg {{ width: 100%; height: 100%; }}
  .link       {{ stroke: #445; stroke-opacity: 0.5; stroke-width: 1; }}
  .xlink-layer {{ display: none; }}
  .xlink-layer.visible {{ display: block; }}
  .xlink      {{ stroke: #f90; stroke-opacity: 0.55; stroke-width: 1.2; fill: none; }}
  .node circle {{
    stroke: rgba(255,255,255,0.2); stroke-width: 1; cursor: grab;
  }}
  .node circle:active {{ cursor: grabbing; }}
  .node text {{
    font-family: monospace; pointer-events: none;
    text-shadow: 0 0 4px #000, 0 0 3px #000; user-select: none;
  }}
  #tooltip {{
    position: fixed; z-index: 20; pointer-events: none;
    background: rgba(10,10,30,0.95); border: 1px solid #556;
    padding: 6px 10px; border-radius: 5px; font-family: monospace;
    font-size: 12px; color: #ddf; max-width: 420px; word-break: break-all;
    opacity: 0; transition: opacity 0.1s;
  }}
</style>
</head>
<body>
<div id="header">
  <h1>Notes System Graph</h1>
  <span class="count">{len(nodes)} nodes &middot; {len(links)} tree &middot; {len(xlinks)} cross</span>
  <div id="legend">{legend_html}</div>
  <div id="controls">
    <button onclick="resetZoom()">Reset</button>
    <button onclick="toggleLabels()">Labels</button>
    <button onclick="toggleXlinks()" id="btn-xlinks">Cross-links</button>
  </div>
</div>
<div id="svg-container"><svg id="graph"></svg></div>
<div id="tooltip"></div>

<script src="https://unpkg.com/d3@7/dist/d3.min.js"></script>
<script>
const nodes  = {nodes_json};
const links  = {links_json};
const xlinks = {xlinks_json};

const W = window.innerWidth, H = window.innerHeight - 52;
const svg = d3.select("#graph").attr("viewBox", [0, 0, W, H]);

// Arrowhead marker for cross-links
svg.append("defs").append("marker")
  .attr("id", "arrow")
  .attr("viewBox", "0 -4 8 8").attr("refX", 12).attr("refY", 0)
  .attr("markerWidth", 5).attr("markerHeight", 5).attr("orient", "auto")
  .append("path").attr("d", "M0,-4L8,0L0,4").attr("fill", "#f90").attr("opacity", 0.7);

const g = svg.append("g");

const zoom = d3.zoom().scaleExtent([0.1, 10]).on("zoom", e => g.attr("transform", e.transform));
svg.call(zoom);
function resetZoom() {{ svg.transition().duration(600).call(zoom.transform, d3.zoomIdentity); }}

const r = d => d.id === "CONTENTS" ? 14 : d.depth === 0 ? 9 : d.depth === 1 ? 7 : d.depth === 2 ? 5 : 4;

// Simulation uses tree links only for structure; xlinks are display-only
const sim = d3.forceSimulation(nodes)
  .force("link",    d3.forceLink(links).id(d => d.id)
                      .distance(d => d.target.depth === 1 ? 85 : d.target.depth === 2 ? 55 : 38)
                      .strength(0.65))
  .force("charge",  d3.forceManyBody().strength(d => d.depth === 0 ? -550 : -110))
  .force("center",  d3.forceCenter(W/2, H/2).strength(0.04))
  .force("collide", d3.forceCollide().radius(d => r(d) + 2));

// Build node lookup for xlink rendering
const nodeById = {{}};
nodes.forEach(n => nodeById[n.id] = n);

const link = g.append("g").selectAll("line").data(links).join("line").attr("class","link");

// Cross-link layer — hide the whole <g> so markers don't ghost when invisible
const xlinkG = g.append("g").attr("class", "xlink-layer");
const xlinkSel = xlinkG.selectAll("line")
  .data(xlinks).join("line")
  .attr("class", "xlink")
  .attr("marker-end", "url(#arrow)");

const node = g.append("g").selectAll("g").data(nodes).join("g").attr("class","node")
  .call(d3.drag()
    .on("start", (e,d) => {{ if(!e.active) sim.alphaTarget(0.3).restart(); d.fx=d.x; d.fy=d.y; }})
    .on("drag",  (e,d) => {{ d.fx=e.x; d.fy=e.y; }})
    .on("end",   (e,d) => {{ if(!e.active) sim.alphaTarget(0); d.fx=null; d.fy=null; }}));

node.append("circle").attr("r", r).attr("fill", d => d.color);

let showAll = false;
const label = node.append("text")
  .attr("dx", d => r(d) + 3).attr("dy", "0.35em")
  .attr("font-size", d => d.id==="CONTENTS" ? 13 : d.depth===0 ? 11 : 9)
  .attr("fill", d => d.depth <= 1 ? "#ddd" : "#aaa")
  .text(d => d.label)
  .attr("display", d => (d.id==="CONTENTS" || d.depth<=1) ? null : "none");

function toggleLabels() {{
  showAll = !showAll;
  label.attr("display", d => showAll ? null : (d.id==="CONTENTS"||d.depth<=1) ? null : "none");
}}

let showXlinks = false;
function toggleXlinks() {{
  showXlinks = !showXlinks;
  xlinkG.classed("visible", showXlinks);
  document.getElementById("btn-xlinks").style.background = showXlinks ? "#553" : "#333";
}}

const tip = document.getElementById("tooltip");
node.on("mouseover", (e,d) => {{
    tip.textContent = d.id; tip.style.opacity = 1;
    d3.select(e.currentTarget).select("circle").attr("stroke","white").attr("stroke-width",2.5);
  }})
  .on("mousemove", e => {{ tip.style.left=(e.clientX+14)+"px"; tip.style.top=(e.clientY-10)+"px"; }})
  .on("mouseout",  (e,d) => {{
    tip.style.opacity = 0;
    d3.select(e.currentTarget).select("circle").attr("stroke","rgba(255,255,255,0.2)").attr("stroke-width",1);
  }});

sim.on("tick", () => {{
  link.attr("x1",d=>d.source.x).attr("y1",d=>d.source.y)
      .attr("x2",d=>d.target.x).attr("y2",d=>d.target.y);
  xlinkSel
    .attr("x1", d => (nodeById[d.source]||d.source).x)
    .attr("y1", d => (nodeById[d.source]||d.source).y)
    .attr("x2", d => (nodeById[d.target]||d.target).x)
    .attr("y2", d => (nodeById[d.target]||d.target).y);
  node.attr("transform", d => `translate(${{d.x}},${{d.y}})`);
}});

setTimeout(() => sim.alphaTarget(0), 4000);
</script>
</body>
</html>"""

# ── Upload via webdav4 ────────────────────────────────────────────────────────

user, _, pwd = netrc.netrc().authenticators(WEBDAV_HOST)
client = webdav4.client.Client(f"https://{WEBDAV_HOST}", auth=(user, pwd))
data = html.encode("utf-8")
client.upload_fileobj(io.BytesIO(data), REMOTE_PATH, overwrite=True)
print(f"Uploaded {len(data):,} bytes → https://{WEBDAV_HOST}{REMOTE_PATH}")
print(f"Nodes: {len(nodes)}   Tree: {len(links)}   Cross: {len(xlinks)}")
