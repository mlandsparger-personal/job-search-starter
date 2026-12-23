#!/usr/bin/env python3
"""
Zero-Dependency Local Resume Importer (`scripts/resume_importer.py`).

Extracts text locally from uploaded PDF, DOCX, Markdown, TXT, or RTF resumes using
Python stdlib and built-in OS tools (macOS PDFKit via JXA / textutil / pure-Python
PDF stream parser / OOXML XML parser), detects candidate metadata for profile
auto-fill, and formats the result into clean ATS-friendly Markdown.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path
from typing import Dict, List, Optional, Tuple


MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".md", ".markdown", ".txt", ".rtf", ".doc"}

_EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\uFE0F\u200D]+",
    flags=re.UNICODE,
)

_SECTION_ALIASES = {
    "summary": "Professional Summary",
    "executive summary": "Professional Summary",
    "professional summary": "Professional Summary",
    "career summary": "Professional Summary",
    "profile": "Professional Summary",
    "about": "Professional Summary",
    "objective": "Professional Summary",
    "core competencies": "Core Competencies",
    "competencies": "Core Competencies",
    "skills": "Core Competencies",
    "technical skills": "Core Competencies",
    "key skills": "Core Competencies",
    "areas of expertise": "Core Competencies",
    "skills & technologies": "Core Competencies",
    "experience": "Professional Experience",
    "work experience": "Professional Experience",
    "professional experience": "Professional Experience",
    "employment history": "Professional Experience",
    "career history": "Professional Experience",
    "relevant experience": "Professional Experience",
    "projects": "Key Projects",
    "key projects": "Key Projects",
    "key personal projects": "Key Personal Projects",
    "personal projects": "Key Personal Projects",
    "education": "Education & Certifications",
    "education & certifications": "Education & Certifications",
    "certifications": "Certifications",
    "awards": "Awards & Recognition",
    "publications": "Publications",
    "volunteer": "Volunteer Experience",
}

_DATE_RANGE_RE = re.compile(
    r"^(?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{4}|(?:19|20)\d{2})\s*(?:[-–—to]+)\s*(?:present|current|now|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{4}|(?:19|20)\d{2})\b",
    flags=re.IGNORECASE,
)


def _strip_emojis(text: str) -> str:
    return _EMOJI_RE.sub("", text or "")


def _clean_extracted_text(raw: str) -> str:
    txt = (raw or "").replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    # Remove invisible zero-width chars
    txt = re.sub(r"[\u200b\u200c\ufeff]", "", txt)
    return "\n".join(line.rstrip() for line in txt.splitlines()).strip()


def extract_text_from_docx_bytes(raw: bytes) -> Tuple[str, str]:
    """Parse word/document.xml cleanly (preserving headings, lists, and links), with textutil fallback."""
    if not raw or not zipfile.is_zipfile(io.BytesIO(raw)):
        return "", "invalid_docx"
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            if "word/document.xml" not in zf.namelist():
                raise ValueError("Missing word/document.xml")

            rels: Dict[str, str] = {}
            if "word/_rels/document.xml.rels" in zf.namelist():
                try:
                    rel_root = ET.fromstring(zf.read("word/_rels/document.xml.rels"))
                    for rel in rel_root:
                        rid = rel.attrib.get("Id", "")
                        target = rel.attrib.get("Target", "")
                        if rid and target:
                            rels[rid] = target
                except Exception:
                    pass

            doc_root = ET.fromstring(zf.read("word/document.xml"))
            w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
            r_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

            out_lines: List[str] = []

            def _read_para(p_el: ET.Element) -> str:
                ppr = p_el.find(f"{w_ns}pPr")
                style_val = ""
                is_list = False
                if ppr is not None:
                    pst = ppr.find(f"{w_ns}pStyle")
                    if pst is not None:
                        style_val = (pst.attrib.get(f"{w_ns}val") or "").lower()
                    if ppr.find(f"{w_ns}numPr") is not None:
                        is_list = True

                parts: List[str] = []
                for child in p_el:
                    tag = child.tag
                    if tag == f"{w_ns}hyperlink":
                        rid = child.attrib.get(f"{r_ns}id", "")
                        href = rels.get(rid, "")
                        link_txt = "".join(t.text or "" for t in child.findall(f".//{w_ns}t")).strip()
                        if href and link_txt and href.lower() not in link_txt.lower() and not link_txt.lower().startswith("http"):
                            parts.append(f"[{link_txt}]({href})")
                        else:
                            parts.append(link_txt or href)
                    elif tag == f"{w_ns}r":
                        for r_child in child:
                            if r_child.tag == f"{w_ns}t":
                                parts.append(r_child.text or "")
                            elif r_child.tag in (f"{w_ns}tab", f"{w_ns}br", f"{w_ns}cr"):
                                parts.append(" ")
                    else:
                        # Catch nested runs (e.g. smartTag, ins)
                        for t_el in child.findall(f".//{w_ns}t"):
                            parts.append(t_el.text or "")

                line = re.sub(r"\s+", " ", "".join(parts)).strip()
                if not line:
                    return ""
                if style_val in ("heading1", "title") and not line.startswith("#"):
                    return f"# {line}"
                if style_val == "heading2" and not line.startswith("#"):
                    return f"## {line}"
                if style_val in ("heading3", "heading4") and not line.startswith("#"):
                    return f"### {line}"
                if is_list and not re.match(r"^(?:[-*\u2022\u25aa\u25cf]|\d+[.)])\s+", line):
                    return f"- {line}"
                return line

            body = doc_root.find(f"{w_ns}body")
            if body is not None:
                for block in body:
                    if block.tag == f"{w_ns}p":
                        txt = _read_para(block)
                        if txt:
                            out_lines.append(txt)
                    elif block.tag == f"{w_ns}tbl":
                        for row in block.findall(f".//{w_ns}tr"):
                            cell_texts: List[str] = []
                            for cell in row.findall(f"{w_ns}tc"):
                                cp = [_read_para(p) for p in cell.findall(f".//{w_ns}p")]
                                cp_clean = " ".join(c for c in cp if c).strip()
                                if cp_clean:
                                    cell_texts.append(cp_clean)
                            if cell_texts:
                                out_lines.append(" | ".join(cell_texts))

            joined = _clean_extracted_text("\n".join(out_lines))
            if len(joined) >= 25:
                return joined, "python-ooxml"
    except Exception:
        pass

    # Fallback: macOS built-in textutil
    if os.path.exists("/usr/bin/textutil"):
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".docx", delete=False) as tf:
                tf.write(raw)
                tmp_path = tf.name
            proc = subprocess.run(
                ["/usr/bin/textutil", "-convert", "txt", "-stdout", tmp_path],
                capture_output=True,
                text=True,
                timeout=15,
            )
            txt = _clean_extracted_text(proc.stdout or "")
            if proc.returncode == 0 and len(txt) >= 20:
                return txt, "macos-textutil"
        except Exception:
            pass
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
    return "", "docx-failed"


def _extract_pdf_via_pure_python(raw: bytes) -> str:
    """Fallback stdlib PDF text stream extractor for literal & hex PDF strings."""
    chunks: List[str] = []
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw, flags=re.S):
        stream_data = m.group(1)
        dec = stream_data
        try:
            dec = zlib.decompress(stream_data)
        except Exception:
            try:
                dec = zlib.decompress(stream_data.strip())
            except Exception:
                dec = stream_data
        for bt in re.findall(rb"BT(.*?)ET", dec, flags=re.S):
            tokens: List[str] = []
            for lit in re.findall(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)", bt):
                s = lit.decode("latin-1", errors="ignore")
                s = (
                    s.replace(r"\(", "(")
                    .replace(r"\)", ")")
                    .replace(r"\\", "\\")
                    .replace(r"\n", "\n")
                    .replace(r"\r", "")
                    .replace(r"\t", " ")
                )
                tokens.append(s)
            if tokens:
                line = "".join(tokens).strip()
                if line:
                    chunks.append(line)
    return _clean_extracted_text("\n".join(chunks))


def extract_text_from_pdf_bytes(raw: bytes) -> Tuple[str, str]:
    """Tiered local PDF text extraction (optional libs -> pdftotext -> macOS PDFKit JXA -> pure-Python)."""
    if not raw:
        return "", "empty"

    # 1. Optional installed Python libraries (never required)
    for mod_name in ("pypdf", "PyPDF2"):
        try:
            mod = __import__(mod_name)
            reader = mod.PdfReader(io.BytesIO(raw))
            pages = [p.extract_text() or "" for p in getattr(reader, "pages", [])]
            txt = _clean_extracted_text("\n\n".join(pages))
            if len(txt) >= 40:
                return txt, mod_name
        except Exception:
            pass

    try:
        pdfplumber = __import__("pdfplumber")
        with pdfplumber.open(io.BytesIO(raw)) as pdf:
            pages = [p.extract_text() or "" for p in pdf.pages]
        txt = _clean_extracted_text("\n\n".join(pages))
        if len(txt) >= 40:
            return txt, "pdfplumber"
    except Exception:
        pass

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
            tf.write(raw)
            tmp_path = tf.name

        # 2. pdftotext CLI if present
        pdftotext_bin = shutil.which("pdftotext")
        if pdftotext_bin:
            try:
                proc = subprocess.run(
                    [pdftotext_bin, "-layout", tmp_path, "-"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                txt = _clean_extracted_text(proc.stdout or "")
                if proc.returncode == 0 and len(txt) >= 40:
                    return txt, "pdftotext"
            except Exception:
                pass

        # 3. macOS native PDFKit via JXA osascript (zero dependencies on macOS)
        if shutil.which("osascript"):
            jxa_code = (
                'ObjC.import("PDFKit");'
                'function run(argv) {'
                '  var url = $.NSURL.fileURLWithPath(argv[0]);'
                '  var doc = $.PDFDocument.alloc.initWithURL(url);'
                '  if (!doc) return "";'
                '  var out = [];'
                '  for (var i = 0; i < doc.pageCount; i++) {'
                '    var s = doc.pageAtIndex(i).string;'
                '    if (s) out.push(ObjC.unwrap(s));'
                '  }'
                '  return out.join("\\n\\n");'
                '}'
            )
            try:
                proc = subprocess.run(
                    ["osascript", "-l", "JavaScript", "-e", jxa_code, tmp_path],
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                txt = _clean_extracted_text(proc.stdout or "")
                if proc.returncode == 0 and len(txt) >= 40:
                    return txt, "macos-pdfkit"
            except Exception:
                pass
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    # 4. Pure-Python zlib stream fallback
    py_txt = _extract_pdf_via_pure_python(raw)
    if len(py_txt) >= 20:
        return py_txt, "python-pdf-stream"
    return "", "pdf-failed"


def extract_text_from_plain_bytes(raw: bytes, ext: str) -> Tuple[str, str]:
    """Decode MD, TXT, RTF, or legacy DOC bytes locally."""
    if not raw:
        return "", "empty"
    e = ext.lower()
    if e in (".rtf", ".doc") and os.path.exists("/usr/bin/textutil"):
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=e, delete=False) as tf:
                tf.write(raw)
                tmp_path = tf.name
            proc = subprocess.run(
                ["/usr/bin/textutil", "-convert", "txt", "-stdout", tmp_path],
                capture_output=True,
                text=True,
                timeout=15,
            )
            txt = _clean_extracted_text(proc.stdout or "")
            if proc.returncode == 0 and txt:
                return txt, "macos-textutil"
        except Exception:
            pass
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    for enc in ("utf-8", "utf-16", "latin-1"):
        try:
            decoded = raw.decode(enc)
            if e == ".rtf":
                decoded = re.sub(r"\\[a-z]+\d*\s?|[{}]", "", decoded)
            return _clean_extracted_text(decoded), ("markdown" if e in (".md", ".markdown") else "plain-text")
        except Exception:
            continue
    return "", "decode-failed"


def detect_candidate_metadata(raw_text: str) -> dict:
    """Heuristically extract name, email, phone, location, LinkedIn, GitHub, and portfolio from top lines."""
    lines = [_strip_emojis(l).strip() for l in (raw_text or "").splitlines() if l.strip()]
    top_chunk = "\n".join(lines[:14])

    email_m = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", top_chunk)
    phone_m = re.search(r"(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}", top_chunk)
    li_m = re.search(r"(?:https?://)?(?:www\.)?linkedin\.com/in/[A-Za-z0-9._%-]+", top_chunk, flags=re.I)
    gh_m = re.search(r"(?:https?://)?(?:www\.)?github\.com/[A-Za-z0-9._-]+", top_chunk, flags=re.I)
    loc_m = re.search(r"\b([A-Z][a-zA-Z .'-]{2,25},\s*[A-Z]{2}(?:\s*\(Remote\))?)\b", top_chunk)

    name = ""
    skip_headings = {"resume", "curriculum vitae", "cv", "summary", "profile", "contact"}
    for ln in lines[:5]:
        cleaned = re.sub(r"^#+\s*", "", ln).strip()
        if not cleaned or "@" in cleaned or "http" in cleaned.lower():
            continue
        if cleaned.lower() in skip_headings:
            continue
        words = cleaned.split()
        if 2 <= len(words) <= 5 and not re.search(r"\d{3,}", cleaned) and "|" not in cleaned:
            name = cleaned
            break

    li_url = ""
    if li_m:
        li_raw = li_m.group(0).rstrip(".,);")
        li_url = li_raw if li_raw.startswith("http") else f"https://www.{li_raw}"
    gh_url = ""
    if gh_m:
        gh_raw = gh_m.group(0).rstrip(".,);")
        gh_url = gh_raw if gh_raw.startswith("http") else f"https://{gh_raw}"

    portfolio = ""
    for url_m in re.finditer(r"https?://[^\s|),>]+", top_chunk, flags=re.I):
        u = url_m.group(0).rstrip(".,);")
        low = u.lower()
        if "linkedin.com" in low or "github.com" in low:
            continue
        portfolio = u
        break

    return {
        "name": name,
        "email": email_m.group(0) if email_m else "",
        "phone": phone_m.group(0) if phone_m else "",
        "location": loc_m.group(1) if loc_m else "",
        "linkedin": li_url,
        "github": gh_url,
        "portfolio": portfolio,
    }


def _normalize_section_heading(line: str) -> Optional[str]:
    clean = re.sub(r"^#+\s*", "", line).strip().rstrip(":").strip()
    clean = re.sub(r"\*+", "", clean).strip()
    low = clean.lower()
    if low in _SECTION_ALIASES:
        return _SECTION_ALIASES[low]
    if clean.isupper() and 2 <= len(clean.split()) <= 5 and len(clean) <= 45:
        return clean.title()
    return None


def structure_resume_markdown(raw_text: str, already_markdown: bool = False) -> str:
    """Convert raw extracted resume text into clean, ATS-friendly Markdown."""
    cleaned = _strip_emojis(_clean_extracted_text(raw_text))
    if not cleaned:
        return ""

    if already_markdown and re.search(r"^#\s+\S", cleaned, re.M) and re.search(r"^##\s+\S", cleaned, re.M):
        return cleaned.strip() + "\n"

    raw_lines = [l.strip() for l in cleaned.splitlines()]
    # Join wrapped lines carefully before formatting
    non_empty = [l for l in raw_lines if l]
    if not non_empty:
        return ""

    out: List[str] = []
    in_experience = False
    found_name = False
    meta = detect_candidate_metadata(cleaned)

    i = 0
    while i < len(non_empty):
        ln = non_empty[i]
        next_ln = non_empty[i + 1] if i + 1 < len(non_empty) else ""

        # Top name line
        if not found_name and i <= 2 and not _normalize_section_heading(ln):
            cand_line = re.sub(r"^#+\s*", "", ln).strip()
            if meta["name"] and cand_line == meta["name"]:
                out.append(f"# {cand_line}")
                found_name = True
                i += 1
                continue
            if i == 0 and len(cand_line.split()) <= 6 and "@" not in cand_line:
                out.append(f"# {cand_line}")
                found_name = True
                i += 1
                continue

        # Standard Section Heading
        sec = _normalize_section_heading(ln)
        if sec:
            if out and out[-1] != "":
                out.append("")
            out.append(f"## {sec}")
            out.append("")
            in_experience = "experience" in sec.lower() or "employment" in sec.lower()
            i += 1
            continue

        # Preserve explicit Markdown H3 headings
        if ln.startswith("### "):
            if out and out[-1] != "":
                out.append("")
            out.append(ln)
            i += 1
            continue

        # Bullet lines (•, *, -, ▪, ◦, ●) + join wrapped continuation lines
        bullet_m = re.match(r"^(?:[-*\u2022\u25aa\u25e6\u25cf\u00b7])\s+(.*)$", ln)
        if bullet_m:
            b_parts = [bullet_m.group(1).strip()]
            while i + 1 < len(non_empty):
                nxt = non_empty[i + 1]
                if (
                    _normalize_section_heading(nxt)
                    or nxt.startswith("#")
                    or re.match(r"^(?:[-*\u2022\u25aa\u25e6\u25cf\u00b7])\s+", nxt)
                    or _DATE_RANGE_RE.match(nxt)
                    or (in_experience and ("|" in nxt or " — " in nxt or " – " in nxt))
                ):
                    break
                # Stop joining if next line ends a previous sentence cleanly and looks like a sub-heading
                if i + 2 < len(non_empty) and _DATE_RANGE_RE.match(non_empty[i + 2]):
                    break
                b_parts.append(nxt)
                i += 1
            out.append(f"- {' '.join(b_parts)}")
            i += 1
            continue

        # Role / Company heading detection inside Professional Experience
        if in_experience and not _DATE_RANGE_RE.match(ln):
            if ("|" in ln or " — " in ln or " – " in ln or _DATE_RANGE_RE.match(next_ln)) and len(ln) <= 110:
                if out and out[-1] != "":
                    out.append("")
                heading = re.sub(r"\s*[—–]\s*", " | ", ln, count=1) if "|" not in ln else ln
                clean_heading = re.sub(r"^#+\s*", "", heading)
                out.append(f"### {clean_heading}")
                i += 1
                continue

        # Date range immediately following Role heading
        if _DATE_RANGE_RE.match(ln):
            out.append(ln)
            out.append("")
            i += 1
            continue

        # Clean contact line near top
        if i <= 6 and ("@" in ln or "linkedin.com" in ln.lower() or "github.com" in ln.lower()):
            contact_parts = [re.sub(r"\s+", " ", ln)]
            while i + 1 < len(non_empty) and i < 6:
                nxt = non_empty[i + 1]
                if (
                    _normalize_section_heading(nxt)
                    or ("http" not in nxt.lower() and "@" not in nxt and "|" not in nxt)
                ):
                    break
                contact_parts.append(nxt)
                i += 1
            out.append(" | ".join(contact_parts))
            out.append("")
            i += 1
            continue

        # Regular text line (or headline right under Name)
        if found_name and len(out) == 1 and len(ln) <= 100 and "|" not in ln and "@" not in ln:
            out.append("")
            clean_headline = re.sub(r"^\*+|\*+$", "", ln)
            out.append(f"**{clean_headline}**")
        else:
            out.append(ln)
        i += 1

    # Collapse triple blank lines
    final_lines: List[str] = []
    for ln in out:
        if ln == "" and final_lines and final_lines[-1] == "":
            continue
        final_lines.append(ln)
    return "\n".join(final_lines).strip() + "\n"


def _ai_polish_markdown(draft_md: str) -> Optional[str]:
    """Optionally refine extracted Markdown structure via local AI CLI without altering any facts."""
    try:
        from resume_tailor import _run_local_ai_cli
    except Exception:
        return None
    prompt = (
        "Clean up the Markdown formatting of this extracted resume ONLY.\n"
        "STRICT RULES:\n"
        "1. Do NOT invent, alter, summarize, or omit ANY employer, job title, date range, school, metric, skill, or accomplishment.\n"
        "2. Preserve exact wording and facts from the extracted text.\n"
        "3. Use clean Markdown sections (`# Name`, contact line with `|`, `## Professional Summary`, `## Core Competencies`, `## Professional Experience` with `### Role | Company` headers and date lines below, `## Education`), zero emojis.\n"
        "4. Return ONLY valid Markdown.\n\n"
        f"EXTRACTED RESUME:\n{draft_md[:12000]}"
    )
    polished = _run_local_ai_cli(prompt, timeout_sec=60)
    if not polished:
        return None
    polished = re.sub(r"^```(?:markdown|md)?\s*|\s*```$", "", polished.strip(), flags=re.IGNORECASE).strip()
    polished = _strip_emojis(polished)
    if len(polished) < max(200, int(len(draft_md) * 0.55)):
        return None
    if "#" not in polished:
        return None
    return polished + "\n"


def import_resume_file(filename: str, raw_bytes: bytes, use_ai_polish: bool = False) -> dict:
    """
    Extract resume text from PDF, DOCX, MD, TXT, or RTF bytes locally and return structured Markdown.
    """
    clean_name = Path(filename or "resume.txt").name
    ext = Path(clean_name).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        return {
            "ok": False,
            "error": f"Unsupported file type '{ext or 'unknown'}'. Upload PDF, DOCX, MD, TXT, or RTF.",
        }
    if not raw_bytes:
        return {"ok": False, "error": "Uploaded file is empty."}
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        return {"ok": False, "error": "File exceeds 10 MB upload limit."}

    if ext == ".pdf":
        raw_text, method = extract_text_from_pdf_bytes(raw_bytes)
    elif ext == ".docx":
        raw_text, method = extract_text_from_docx_bytes(raw_bytes)
    else:
        raw_text, method = extract_text_from_plain_bytes(raw_bytes, ext)

    warnings: List[str] = []
    if not raw_text or len(raw_text.strip()) < 25:
        return {
            "ok": False,
            "error": "Could not extract readable text from this file (it may be an image-only scanned PDF). Try saving as a text-based PDF, DOCX, or TXT/MD file.",
            "extractor": method,
        }

    meta = detect_candidate_metadata(raw_text)
    structured_md = structure_resume_markdown(raw_text, already_markdown=(ext in (".md", ".markdown")))
    ai_polished = False
    if use_ai_polish and structured_md:
        ai_out = _ai_polish_markdown(structured_md)
        if ai_out:
            structured_md = ai_out
            ai_polished = True
        else:
            warnings.append("Local AI polish unavailable or bypassed; used local Markdown formatter.")

    return {
        "ok": True,
        "filename": clean_name,
        "extractor": method,
        "ai_polished": ai_polished,
        "detected_candidate": meta,
        "markdown": structured_md,
        "char_count": len(structured_md),
        "warnings": warnings,
    }
