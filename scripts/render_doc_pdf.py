"""Render a Markdown document to print-ready HTML for PDF export.

Pipeline: Markdown -> HTML (python-markdown, tables extension) -> PDF
(headless Chrome --print-to-pdf).

Usage:
    .venv/bin/python scripts/render_doc_pdf.py [source.md] [output.html]

Defaults to docs/PHASE_1_2_UPDATE.md (compatibility with the first export).
The PDF step (run separately):

    /opt/google/chrome/chrome --headless --no-sandbox \
        --print-to-pdf=<name>.pdf --no-pdf-header-footer file://<output.html>
"""

from __future__ import annotations

import sys
from pathlib import Path

import markdown

PROJECT_ROOT = Path(__file__).resolve().parent.parent

CSS = """
@page { size: A4; margin: 18mm 16mm; }
* { box-sizing: border-box; }
body {
  font-family: 'Segoe UI', 'Helvetica Neue', Arial, sans-serif;
  font-size: 10.5pt; line-height: 1.55; color: #1a2230; margin: 0;
}
h1 {
  font-size: 20pt; color: #0d2b52; border-bottom: 3px solid #2c5aa0;
  padding-bottom: 8px; margin: 0 0 14px;
}
h2 {
  font-size: 14.5pt; color: #0d2b52; border-bottom: 1.5px solid #b9c6d8;
  padding-bottom: 4px; margin: 26px 0 10px;
}
h3 { font-size: 12pt; color: #17365d; margin: 18px 0 8px; }
h4 { font-size: 11pt; color: #17365d; margin: 14px 0 6px; }
p { margin: 6px 0; }
ul, ol { margin: 6px 0; padding-left: 22px; }
li { margin: 3px 0; }
strong { color: #0d2b52; }
code {
  font-family: 'Consolas', 'DejaVu Sans Mono', monospace;
  background: #eef2f7; border: 1px solid #d5deea;
  border-radius: 3px; padding: 0.5px 4px; font-size: 9pt; color: #17365d;
}
pre {
  background: #0f141a; color: #d8e2ee; border-radius: 6px;
  padding: 10px 14px; overflow-x: hidden; white-space: pre-wrap;
  word-wrap: break-word; font-size: 8.5pt; line-height: 1.45;
}
pre code { background: none; border: none; color: inherit; padding: 0; }
table {
  border-collapse: collapse; width: 100%; margin: 10px 0 14px; font-size: 9pt;
}
th {
  background: #17365d; color: #ffffff; text-align: left;
  padding: 6px 9px; font-size: 8.5pt; text-transform: uppercase; letter-spacing: 0.3px;
}
td { border: 1px solid #c4cfdd; padding: 5px 9px; vertical-align: top; }
tr:nth-child(even) td { background: #f4f7fb; }
blockquote {
  border-left: 4px solid #2c5aa0; margin: 10px 0; padding: 4px 14px;
  background: #eef2f7; color: #33445c;
}
hr { border: none; border-top: 1px solid #b9c6d8; margin: 18px 0; }
em { color: #33445c; }
"""


def render(source: Path, output: Path) -> None:
    text = source.read_text(encoding="utf-8")
    body = markdown.markdown(text, extensions=["tables", "fenced_code", "sane_lists"])
    html = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{source.stem}</title>
<style>{CSS}</style>
</head>
<body>
{body}
</body>
</html>"""
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(html, encoding="utf-8")
    print(f"HTML written: {output}")


def main() -> int:
    args = sys.argv[1:]
    source = Path(args[0]) if args else PROJECT_ROOT / "docs" / "PHASE_1_2_UPDATE.md"
    output = Path(args[1]) if len(args) > 1 else Path("/tmp/opencode") / f"{source.stem}.html"
    if not source.exists():
        print(f"Source not found: {source}")
        return 1
    render(source, output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
