#!/usr/bin/env python3
"""
Document Builder for Job Search Repository.
Converts Markdown resumes and cover letters into:
  1. Clean, ATS-friendly Word (.docx) files (pure Python OOXML zip builder, zero external deps required)
  2. Crisp, ATS-friendly PDF files (via Google Chrome headless print-to-PDF, with pure-Python PDF fallback)
  3. Styled HTML preview files
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import List, Tuple


ROOT_DIR = Path(__file__).resolve().parent.parent


def get_candidate_file_prefix() -> str:
    """Derive a clean filesystem-safe prefix (e.g. 'Candidate_Name' or 'Your_Name') from master/profile.json."""
    profile_path = ROOT_DIR / "master" / "profile.json"
    raw_name = ""
    if profile_path.exists():
        try:
            prof = json.loads(profile_path.read_text(encoding="utf-8"))
            raw_name = str((prof.get("candidate") or {}).get("name") or "").strip()
        except Exception:
            raw_name = ""
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", raw_name).strip("_")
    return cleaned or "Candidate"


def parse_inline_markdown(text: str) -> List[Tuple[str, bool, bool, str]]:
    """
    Parse inline markdown into segments: (text, is_bold, is_italic, link_url).
    Handles **bold**, *italic*, and [label](url).
    """
    tokens: List[Tuple[str, bool, bool, str]] = []
    pattern = re.compile(
        r"(\[([^\]]+)\]\(([^)]+)\)|\*\*([^*]+)\*\*|\*([^*]+)\*)"
    )
    pos = 0
    for match in pattern.finditer(text):
        if match.start() > pos:
            tokens.append((text[pos:match.start()], False, False, ""))
        full = match.group(0)
        if full.startswith("["):
            label = match.group(2)
            url = match.group(3)
            tokens.append((label, False, False, url))
        elif full.startswith("**"):
            tokens.append((match.group(4), True, False, ""))
        elif full.startswith("*"):
            tokens.append((match.group(5), False, True, ""))
        pos = match.end()
    if pos < len(text):
        tokens.append((text[pos:], False, False, ""))
    return tokens


def inline_md_to_html(text: str) -> str:
    """Convert inline markdown bold/italic/links into safe HTML."""
    out: List[str] = []
    for seg_text, is_bold, is_italic, url in parse_inline_markdown(text):
        escaped = html.escape(seg_text)
        if url:
            safe_url = html.escape(url, quote=True)
            out.append(f'<a href="{safe_url}">{escaped}</a>')
        elif is_bold:
            out.append(f"<strong>{escaped}</strong>")
        elif is_italic:
            out.append(f"<em>{escaped}</em>")
        else:
            out.append(escaped)
    return "".join(out)


_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0000FE0F"
    "\U0000200D"
    "]+",
    flags=re.UNICODE,
)


def _strip_doc_emojis(text: str, is_contact: bool = False) -> str:
    """Strip decorative emojis from resumes/cover letters and normalize contact separators."""
    if not text:
        return ""
    cleaned = _EMOJI_RE.sub("", text)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()
    if is_contact:
        cleaned = re.sub(r"\s*\|\s*", " · ", cleaned).strip(" ·")
    return cleaned


def _is_date_line(line: str) -> bool:
    s = line.strip()
    if not s or s.startswith(("#", "-", "*")) or len(s) > 48:
        return False
    return bool(re.search(r"\b(?:19|20)\d{2}\b|\bPresent\b", s)) and not s.endswith(".")


def markdown_to_html_document(md_content: str, title: str = "Resume") -> str:
    """Convert Markdown text into a modern, print-ready, ATS-friendly 2026 HTML document."""
    is_cover = "cover" in title.lower() or (
        "## professional experience" not in md_content.lower() and "dear " in md_content.lower()
    )
    raw_lines = md_content.splitlines()
    lines = [ln.rstrip() for ln in raw_lines]

    header_parts: List[str] = []
    body_parts: List[str] = []
    in_list = False
    in_header = False
    header_closed = False

    def close_list() -> None:
        nonlocal in_list
        if in_list:
            body_parts.append("</ul>")
            in_list = False

    i = 0
    while i < len(lines):
        stripped = lines[i].strip()

        if not stripped:
            close_list()
            if in_header and len(header_parts) >= 2:
                in_header = False
                header_closed = True
            i += 1
            continue

        if stripped in ("---", "***", "___"):
            close_list()
            if not in_header:
                body_parts.append("<hr/>")
            i += 1
            continue

        if stripped.startswith("# "):
            close_list()
            clean_h1 = _strip_doc_emojis(stripped[2:].strip())
            if not header_closed:
                in_header = True
                header_parts.append(f"<h1>{inline_md_to_html(clean_h1)}</h1>")
            else:
                body_parts.append(f"<h1>{inline_md_to_html(clean_h1)}</h1>")
            i += 1
            continue

        # Header subtitle/headline & contact line right after `# Name`
        if in_header and not stripped.startswith("## "):
            is_contact = "@" in stripped or ("|" in stripped and "http" in stripped.lower()) or "·" in stripped
            clean_ln = _strip_doc_emojis(stripped, is_contact=is_contact)
            if is_contact:
                header_parts.append(f'<div class="doc-contact">{inline_md_to_html(clean_ln)}</div>')
                in_header = False
                header_closed = True
            elif clean_ln.startswith("**") and clean_ln.endswith("**"):
                header_parts.append(f'<div class="doc-subtitle">{inline_md_to_html(clean_ln.strip("*").strip())}</div>')
            else:
                header_parts.append(f'<div class="doc-meta">{inline_md_to_html(clean_ln)}</div>')
            i += 1
            continue

        if in_header:
            in_header = False
            header_closed = True

        if stripped.startswith("## "):
            close_list()
            clean_h2 = _strip_doc_emojis(stripped[3:].strip())
            body_parts.append(f"<h2>{inline_md_to_html(clean_h2)}</h2>")
        elif stripped.startswith("### "):
            close_list()
            clean_h3 = _strip_doc_emojis(stripped[4:].strip())
            # Pair role/company header with following date line into a sleek flex row
            next_nonblank = ""
            if i + 1 < len(lines) and _is_date_line(lines[i + 1]):
                next_nonblank = _strip_doc_emojis(lines[i + 1].strip())
                i += 1
            if next_nonblank:
                body_parts.append(
                    f'<div class="exp-header"><h3>{inline_md_to_html(clean_h3)}</h3>'
                    f'<span class="exp-date">{html.escape(next_nonblank)}</span></div>'
                )
            else:
                body_parts.append(f"<h3>{inline_md_to_html(clean_h3)}</h3>")
        elif stripped.startswith("#### "):
            close_list()
            clean_h4 = _strip_doc_emojis(stripped[5:].strip())
            body_parts.append(f"<h4>{inline_md_to_html(clean_h4)}</h4>")
        elif stripped.startswith("- ") or stripped.startswith("* "):
            if not in_list:
                body_parts.append("<ul>")
                in_list = True
            clean_li = _strip_doc_emojis(stripped[2:].strip())
            body_parts.append(f"<li>{inline_md_to_html(clean_li)}</li>")
        else:
            close_list()
            clean_p = _strip_doc_emojis(stripped)
            cls = ' class="letter-re"' if (is_cover and clean_p.lower().startswith("**re:")) else ""
            body_parts.append(f"<p{cls}>{inline_md_to_html(clean_p)}</p>")

        i += 1

    close_list()
    header_html = f'<header class="doc-header">{"".join(header_parts)}</header>' if header_parts else ""
    body_html = header_html + "\n" + "\n".join(body_parts)
    page_margin = "0.62in 0.72in" if is_cover else "0.48in 0.56in"
    base_font = "10.3pt" if is_cover else "9.8pt"
    line_h = "1.48" if is_cover else "1.38"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>{html.escape(title)}</title>
<style>
  @page {{
    size: letter;
    margin: {page_margin};
  }}
  body {{
    font-family: "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", "Helvetica Neue", Arial, sans-serif;
    font-size: {base_font};
    line-height: {line_h};
    color: #1f2937;
    margin: 0;
    padding: 0;
    -webkit-font-smoothing: antialiased;
  }}
  .doc-header {{
    border-bottom: 1.5pt solid #0f4c5c;
    padding-bottom: 8pt;
    margin-bottom: {"16pt" if is_cover else "10pt"};
  }}
  .doc-header h1 {{
    font-size: 20pt;
    font-weight: 700;
    margin: 0 0 2pt 0;
    color: #0f172a;
    letter-spacing: -0.4px;
  }}
  .doc-subtitle {{
    font-size: 10.5pt;
    font-weight: 600;
    color: #0f4c5c;
    margin: 0 0 3pt 0;
  }}
  .doc-contact {{
    font-size: 9pt;
    color: #475569;
    line-height: 1.35;
  }}
  h1 {{
    font-size: 20pt;
    font-weight: 700;
    margin: 0 0 4pt 0;
    color: #0f172a;
    letter-spacing: -0.4px;
  }}
  h2 {{
    font-size: 9.2pt;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 1.1px;
    color: #0f4c5c;
    border-bottom: 0.75pt solid #cbd5e1;
    padding-bottom: 2.5pt;
    margin: 11pt 0 5.5pt 0;
    break-after: avoid;
    page-break-after: avoid;
  }}
  .exp-header {{
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 12pt;
    margin: 7.5pt 0 2.5pt 0;
    break-after: avoid;
    page-break-after: avoid;
  }}
  .exp-header h3 {{
    margin: 0;
  }}
  .exp-date {{
    font-size: 9pt;
    font-weight: 500;
    color: #475569;
    white-space: nowrap;
  }}
  h3 {{
    font-size: 10.2pt;
    font-weight: 700;
    color: #0f172a;
    margin: 7.5pt 0 2pt 0;
    break-after: avoid;
    page-break-after: avoid;
  }}
  h4 {{
    font-size: 9.8pt;
    font-weight: 600;
    color: #334155;
    margin: 5pt 0 2pt 0;
  }}
  p {{
    margin: 0 0 {"9pt" if is_cover else "5.5pt"} 0;
  }}
  p.letter-re {{
    color: #0f4c5c;
    margin: 6pt 0 10pt 0;
  }}
  ul {{
    margin: 1.5pt 0 6.5pt 0;
    padding-left: 14pt;
  }}
  li {{
    margin-bottom: 2.8pt;
    padding-left: 1.5pt;
  }}
  li::marker {{
    color: #0f4c5c;
  }}
  a {{
    color: #0f4c5c;
    text-decoration: none;
  }}
  hr {{
    border: none;
    border-top: 0.75pt solid #cbd5e1;
    margin: 8pt 0;
  }}
</style>
</head>
<body>
{body_html}
</body>
</html>
"""


def markdown_to_docx(md_content: str, output_path: Path) -> Path:
    """
    Generate a clean, ATS-friendly .docx (Office Open XML) file directly from Markdown.
    Compatible with Microsoft Word, Google Docs (auto-converts to native Google Doc), and ATS parsers.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    lines = md_content.splitlines()

    paragraphs_xml: List[str] = []

    def make_runs_xml(text: str, default_bold: bool = False, default_size_half_pts: int = 20, color_hex: str = "1F2937") -> str:
        runs: List[str] = []
        for seg_text, is_bold, is_italic, url in parse_inline_markdown(text):
            if not seg_text:
                continue
            rpr = [
                '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/>',
                f'<w:sz w:val="{default_size_half_pts}"/>',
                f'<w:szCs w:val="{default_size_half_pts}"/>',
            ]
            if default_bold or is_bold:
                rpr.append("<w:b/>")
            if is_italic:
                rpr.append("<w:i/>")
            if url:
                rpr.append('<w:color w:val="0F4C5C"/>')
            else:
                rpr.append(f'<w:color w:val="{color_hex}"/>')

            escaped_text = (
                seg_text.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
            )
            runs.append(
                f"<w:r><w:rPr>{''.join(rpr)}</w:rPr>"
                f'<w:t xml:space="preserve">{escaped_text}</w:t></w:r>'
            )
        return "".join(runs)

    i = 0
    saw_h1 = False
    while i < len(lines):
        stripped = lines[i].strip()
        if not stripped or stripped in ("---", "***", "___"):
            i += 1
            continue

        if stripped.startswith("# "):
            saw_h1 = True
            clean = _strip_doc_emojis(stripped[2:].strip())
            runs_xml = make_runs_xml(clean, default_bold=True, default_size_half_pts=38, color_hex="0F172A")
            paragraphs_xml.append(
                f'<w:p><w:pPr><w:spacing w:before="0" w:after="40"/></w:pPr>{runs_xml}</w:p>'
            )
        elif saw_h1 and not stripped.startswith(("## ", "### ", "- ", "* ")) and ("@" in stripped or (stripped.startswith("**") and stripped.endswith("**") and i <= 5)):
            is_contact = "@" in stripped or "·" in stripped or "|" in stripped
            clean = _strip_doc_emojis(stripped, is_contact=is_contact)
            if is_contact:
                runs_xml = make_runs_xml(clean, default_bold=False, default_size_half_pts=18, color_hex="475569")
                paragraphs_xml.append(
                    '<w:p><w:pPr>'
                    '<w:spacing w:before="0" w:after="140"/>'
                    '<w:pBdr><w:bottom w:val="single" w:sz="12" w:space="6" w:color="0F4C5C"/></w:pBdr>'
                    f'</w:pPr>{runs_xml}</w:p>'
                )
                saw_h1 = False
            else:
                runs_xml = make_runs_xml(clean.strip("*").strip(), default_bold=True, default_size_half_pts=21, color_hex="0F4C5C")
                paragraphs_xml.append(
                    f'<w:p><w:pPr><w:spacing w:before="0" w:after="40"/></w:pPr>{runs_xml}</w:p>'
                )
        elif stripped.startswith("## "):
            saw_h1 = False
            clean = _strip_doc_emojis(stripped[3:].strip()).upper()
            runs_xml = make_runs_xml(clean, default_bold=True, default_size_half_pts=19, color_hex="0F4C5C")
            paragraphs_xml.append(
                '<w:p><w:pPr>'
                '<w:keepNext/>'
                '<w:spacing w:before="180" w:after="70"/>'
                '<w:pBdr><w:bottom w:val="single" w:sz="6" w:space="3" w:color="CBD5E1"/></w:pBdr>'
                f'</w:pPr>{runs_xml}</w:p>'
            )
        elif stripped.startswith("### "):
            saw_h1 = False
            clean = _strip_doc_emojis(stripped[4:].strip())
            runs_xml = make_runs_xml(clean, default_bold=True, default_size_half_pts=21, color_hex="0F172A")
            next_date = ""
            if i + 1 < len(lines) and _is_date_line(lines[i + 1]):
                next_date = _strip_doc_emojis(lines[i + 1].strip())
                i += 1
            if next_date:
                date_run = (
                    '<w:r><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/>'
                    '<w:sz w:val="18"/><w:szCs w:val="18"/><w:color w:val="475569"/></w:rPr><w:tab/></w:r>'
                    + make_runs_xml(next_date, default_bold=False, default_size_half_pts=18, color_hex="475569")
                )
                paragraphs_xml.append(
                    '<w:p><w:pPr>'
                    '<w:keepNext/>'
                    '<w:tabs><w:tab w:val="right" w:pos="10800"/></w:tabs>'
                    '<w:spacing w:before="130" w:after="30"/>'
                    f'</w:pPr>{runs_xml}{date_run}</w:p>'
                )
            else:
                paragraphs_xml.append(
                    f'<w:p><w:pPr><w:keepNext/><w:spacing w:before="130" w:after="30"/></w:pPr>{runs_xml}</w:p>'
                )
        elif stripped.startswith("#### "):
            clean = _strip_doc_emojis(stripped[5:].strip())
            runs_xml = make_runs_xml(clean, default_bold=True, default_size_half_pts=20, color_hex="334155")
            paragraphs_xml.append(
                f'<w:p><w:pPr><w:keepNext/><w:spacing w:before="90" w:after="20"/></w:pPr>{runs_xml}</w:p>'
            )
        elif stripped.startswith("- ") or stripped.startswith("* "):
            bullet_text = "•  " + _strip_doc_emojis(stripped[2:].strip())
            runs_xml = make_runs_xml(bullet_text, default_bold=False, default_size_half_pts=20, color_hex="1F2937")
            paragraphs_xml.append(
                '<w:p><w:pPr>'
                '<w:spacing w:before="15" w:after="45"/>'
                '<w:ind w:left="340" w:hanging="180"/>'
                f'</w:pPr>{runs_xml}</w:p>'
            )
        else:
            clean = _strip_doc_emojis(stripped)
            runs_xml = make_runs_xml(clean, default_bold=False, default_size_half_pts=20, color_hex="1F2937")
            paragraphs_xml.append(
                f'<w:p><w:pPr><w:spacing w:before="0" w:after="85"/></w:pPr>{runs_xml}</w:p>'
            )

        i += 1

    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    {''.join(paragraphs_xml)}
    <w:sectPr>
      <w:pgSz w:w="12240" w:h="15840"/>
      <w:pgMar w:top="720" w:right="720" w:bottom="720" w:left="720" w:header="720" w:footer="720" w:gutter="0"/>
    </w:sectPr>
  </w:body>
</w:document>"""

    content_types_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""

    rels_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""

    with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as docx_zip:
        docx_zip.writestr("[Content_Types].xml", content_types_xml)
        docx_zip.writestr("_rels/.rels", rels_xml)
        docx_zip.writestr("word/document.xml", document_xml)

    return output_path


def _fallback_pure_python_pdf(md_content: str, output_path: Path) -> Path:
    """
    Pure-Python PDF 1.4 generator using standard Type1 Helvetica fonts.
    Guarantees a valid, ATS-readable PDF even in restricted sandbox environments.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)

    def pdf_escape(s: str) -> str:
        # Normalize common unicode punctuation to ASCII equivalents for Type1 Helvetica
        replacements = {
            "—": "--",
            "–": "-",
            "•": "*",
            "“": '"',
            "”": '"',
            "’": "'",
            "‘": "'",
            "…": "...",
            "📍": "",
            "📞": "",
            "✉️": "",
            "✉": "",
            "🌐": "",
            "🚀": "",
            "\ufe0f": "",
        }
        for k, v in replacements.items():
            s = s.replace(k, v)
        s = s.encode("latin-1", "replace").decode("latin-1")
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    def wrap_line(text: str, max_chars: int) -> List[str]:
        words = text.split()
        if not words:
            return [""]
        wrapped: List[str] = []
        current = words[0]
        for w in words[1:]:
            if len(current) + 1 + len(w) <= max_chars:
                current += " " + w
            else:
                wrapped.append(current)
                current = w
        wrapped.append(current)
        return wrapped

    # Build layout items: (font_key, size, leading, indent, text)
    # /F1 = Helvetica, /F2 = Helvetica-Bold, /F3 = Helvetica-Oblique
    items: List[Tuple[str, int, int, int, str]] = []
    for raw_line in md_content.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            items.append(("F1", 10, 6, 0, ""))
            continue
        if stripped in ("---", "***", "___"):
            items.append(("F1", 10, 8, 0, ""))
            continue

        # Strip markdown syntax for plain text rendering
        clean = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", stripped)
        clean = clean.replace("**", "")

        if clean.startswith("# "):
            items.append(("F2", 18, 22, 0, clean[2:].strip()))
        elif clean.startswith("## "):
            items.append(("F1", 10, 8, 0, ""))
            items.append(("F2", 12, 16, 0, clean[3:].strip().upper()))
        elif clean.startswith("### "):
            items.append(("F2", 11, 15, 0, clean[4:].strip()))
        elif clean.startswith("- ") or clean.startswith("* "):
            body = clean[2:].strip().replace("*", "")
            for idx, wline in enumerate(wrap_line(body, 86)):
                prefix = "*  " if idx == 0 else "   "
                items.append(("F1", 10, 14, 12, prefix + wline))
        else:
            is_italic = stripped.startswith("*") and stripped.endswith("*") and not stripped.startswith("**")
            body = clean.strip("*")
            font_key = "F3" if is_italic else "F1"
            for wline in wrap_line(body, 92):
                items.append((font_key, 10, 14, 0, wline))

    # Paginate into Letter pages (612 x 792 pt)
    pages_streams: List[str] = []
    margin_left = 48
    margin_top = 744
    margin_bottom = 48

    current_cmds: List[str] = []
    y = margin_top

    for font_key, size, leading, indent, text in items:
        if y - leading < margin_bottom:
            pages_streams.append("\n".join(current_cmds))
            current_cmds = []
            y = margin_top
        y -= leading
        if text:
            x = margin_left + indent
            current_cmds.append(f"BT /{font_key} {size} Tf {x} {y} Td ({pdf_escape(text)}) Tj ET")

    if current_cmds or not pages_streams:
        pages_streams.append("\n".join(current_cmds))

    # Assemble PDF objects
    objects: List[bytes] = []

    def add_obj(content: bytes) -> int:
        objects.append(content)
        return len(objects)

    font1_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    font2_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>")
    font3_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Oblique >>")

    pages_root_id = add_obj(b"")  # placeholder
    page_ids: List[int] = []

    for stream_str in pages_streams:
        stream_bytes = stream_str.encode("latin-1")
        content_id = add_obj(
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("latin-1")
            + stream_bytes
            + b"\nendstream"
        )
        page_id = add_obj(
            f"<< /Type /Page /Parent {pages_root_id} 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font1_id} 0 R /F2 {font2_id} 0 R /F3 {font3_id} 0 R >> >> "
            f"/Contents {content_id} 0 R >>".encode("latin-1")
        )
        page_ids.append(page_id)

    kids_str = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[pages_root_id - 1] = (
        f"<< /Type /Pages /Kids [{kids_str}] /Count {len(page_ids)} >>".encode("latin-1")
    )
    catalog_id = add_obj(f"<< /Type /Catalog /Pages {pages_root_id} 0 R >>".encode("latin-1"))

    out = bytearray(b"%PDF-1.4\n")
    offsets: List[int] = []
    for idx, obj_bytes in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("latin-1"))
        out.extend(obj_bytes)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("latin-1"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets:
        out.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n".encode("latin-1")
    )

    output_path.write_bytes(bytes(out))
    return output_path


def markdown_to_pdf(md_content: str, output_path: Path, title: str = "Resume") -> Path:
    """
    Render Markdown to a styled PDF via headless Chrome if available,
    falling back to the pure-Python PDF generator if sandboxed or Chrome is unavailable.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    html_doc = markdown_to_html_document(md_content, title=title)

    chrome_candidates = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    ]
    chrome_bin = next((c for c in chrome_candidates if os.path.exists(c)), None)

    if chrome_bin:
        with tempfile.TemporaryDirectory() as tmpdir:
            html_file = Path(tmpdir) / "doc.html"
            html_file.write_text(html_doc, encoding="utf-8")
            try:
                cmd = [
                    chrome_bin,
                    "--headless",
                    "--disable-gpu",
                    "--no-pdf-header-footer",
                    f"--print-to-pdf={output_path}",
                    f"file://{html_file}",
                ]
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
                if res.returncode == 0 and output_path.exists() and output_path.stat().st_size > 500:
                    return output_path
            except Exception:
                pass

    return _fallback_pure_python_pdf(md_content, output_path)


def build_single_markdown(md_path: Path, output_dir: Path | None = None, base_name: str | None = None) -> dict:
    """Build HTML, DOCX, and PDF from a single Markdown file."""
    md_path = md_path.resolve()
    md_content = md_path.read_text(encoding="utf-8")
    out_dir = (output_dir or md_path.parent / "exports").resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    stem = base_name or md_path.stem
    html_path = out_dir / f"{stem}.html"
    docx_path = out_dir / f"{stem}.docx"
    pdf_path = out_dir / f"{stem}.pdf"

    html_path.write_text(markdown_to_html_document(md_content, title=stem), encoding="utf-8")
    markdown_to_docx(md_content, docx_path)
    markdown_to_pdf(md_content, pdf_path, title=stem)

    return {
        "source": str(md_path),
        "html": str(html_path),
        "docx": str(docx_path),
        "pdf": str(pdf_path),
    }


def _extract_verified_employers() -> set[str]:
    """Read verified employer names dynamically from master/master-resume.md."""
    master_md = ROOT_DIR / "master" / "master-resume.md"
    employers: set[str] = set()
    if not master_md.exists():
        return employers
    text = master_md.read_text(encoding="utf-8")
    for m in re.finditer(r"(?:^###\s+[^|\n]+\|\s*|^\-\s+\*\*[^|\n]+\|\s*)([^\n–—(]+)", text, re.MULTILINE):
        org = m.group(1).strip().rstrip("*").strip()
        for part in re.split(r"\s*[&/]\s*|,\s*LLC", org):
            clean = part.strip().lower()
            if len(clean) >= 3:
                employers.add(clean)
    return employers


def audit_application_employers(app_dir: Path, slug: str) -> list[str]:
    """Warn if resume.md or cover-letter.md cites an unverified employer outside master-resume.md."""
    verified = _extract_verified_employers()
    if not verified:
        return []
    target_tokens = {t for t in slug.lower().split("-") if len(t) >= 3}
    warnings: list[str] = []
    for fname in ("resume.md", "cover-letter.md"):
        fpath = app_dir / fname
        if not fpath.exists():
            continue
        txt = fpath.read_text(encoding="utf-8")
        # Check experience headings: ### Role | Employer
        for m in re.finditer(r"^###\s+[^|\n]+\|\s*([^\n–—(]+)", txt, re.MULTILINE):
            org = m.group(1).strip().lower()
            if not any(v in org for v in verified) and not any(t in org for t in target_tokens):
                warnings.append(f"{fname}: unrecognized experience employer '{m.group(1).strip()}'")
        # Check explicit role-at-org phrases in cover letters
        for m in re.finditer(r"(?:Director of Technology|Engineer|Lead|Manager|Consultant)\s+at\s+\*{0,2}([A-Z][A-Za-z0-9 &.,'-]{2,40}?)(?:\*{0,2}[.,;\n])", txt):
            org = m.group(1).strip().lower()
            if not any(v in org for v in verified) and not any(t in org for t in target_tokens):
                warnings.append(f"{fname}: unverified org phrase 'at {m.group(1).strip()}'")
    for w in warnings:
        print(f"⚠️  [Employer Audit Warning] {w}")
    return warnings


def build_application_docs(slug: str) -> dict:
    """Build both resume and cover letter exports for a given application folder."""
    app_dir = ROOT_DIR / "applications" / slug
    if not app_dir.exists():
        raise FileNotFoundError(f"Application folder not found: {app_dir}")

    audit_application_employers(app_dir, slug)

    export_dir = app_dir / "exports"
    results = {}
    prefix = get_candidate_file_prefix()

    resume_md = app_dir / "resume.md"
    if resume_md.exists():
        results["resume"] = build_single_markdown(
            resume_md, export_dir, base_name=f"{prefix}_Resume"
        )

    cover_md = app_dir / "cover-letter.md"
    if cover_md.exists():
        results["cover_letter"] = build_single_markdown(
            cover_md, export_dir, base_name=f"{prefix}_Cover_Letter"
        )

    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Build PDF, DOCX, and HTML from Markdown resumes/cover letters.")
    parser.add_argument("--app", help="Application slug inside applications/ (e.g. acme-senior-engineer)")
    parser.add_argument("--master", action="store_true", help="Build exports for master/master-resume.md")
    parser.add_argument("--file", help="Path to a specific Markdown file to build")
    args = parser.parse_args()

    if args.master:
        master_md = ROOT_DIR / "master" / "master-resume.md"
        prefix = get_candidate_file_prefix()
        res = build_single_markdown(master_md, ROOT_DIR / "master" / "exports", base_name=f"{prefix}_Master_Resume")
        print(f"Built Master Resume exports:\n  PDF:  {res['pdf']}\n  DOCX: {res['docx']}\n  HTML: {res['html']}")
        tracks_dir = ROOT_DIR / "master" / "tracks"
        if tracks_dir.exists():
            track_names = {
                "sre-cloudops-resume": f"{prefix}_SRE_CloudOps_Resume",
                "qa-release-leadership-resume": f"{prefix}_QA_Release_Leadership_Resume",
                "edtech-integration-resume": f"{prefix}_EdTech_Integration_Resume",
                "director-of-tech-resume": f"{prefix}_Director_of_Tech_Resume",
            }
            for track_md in sorted(tracks_dir.glob("*.md")):
                bname = track_names.get(track_md.stem, f"{prefix}_{track_md.stem}")
                tres = build_single_markdown(track_md, ROOT_DIR / "master" / "exports", base_name=bname)
                print(f"Built Track ({track_md.stem}) exports:\n  PDF:  {tres['pdf']}\n  DOCX: {tres['docx']}")
    elif args.app:
        res = build_application_docs(args.app)
        for kind, paths in res.items():
            print(f"Built {kind} for {args.app}:\n  PDF:  {paths['pdf']}\n  DOCX: {paths['docx']}")
    elif args.file:
        res = build_single_markdown(Path(args.file))
        print(f"Built exports:\n  PDF:  {res['pdf']}\n  DOCX: {res['docx']}")
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
