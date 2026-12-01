#!/usr/bin/env python3
"""
Google Drive & Google Docs Full Two-Way Sync for Job Search Repository.

Capabilities via the Google Apps Script Bridge (or OAuth):
  - `list-folder --folder <FOLDER_URL_OR_ID>`: List all files/subfolders in a Drive folder
  - `search --query "resume"`: Search across your Google Drive for resumes & cover letters
  - `pull-all --folder <FOLDER_URL_OR_ID>`: Pull all historical resumes & cover letters into master/drive_context/
  - `pull-master --doc <DOC_URL_OR_ID>`: Pull your Master Resume into master/master-resume.md
  - `push --app <slug>`: Push tailored resumes/cover letters back to Google Drive as editable Google Docs
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Dict, List, Optional

from build_docs import build_application_docs, build_single_markdown, get_candidate_file_prefix

ROOT_DIR = Path(__file__).resolve().parent.parent
PROFILE_PATH = ROOT_DIR / "master" / "profile.json"
MASTER_MD_PATH = ROOT_DIR / "master" / "master-resume.md"
DRIVE_CONTEXT_DIR = ROOT_DIR / "master" / "drive_context"


def extract_drive_id(url_or_id: str) -> str:
    """Extract a Google Doc, File, or Folder ID from any Google Drive/Docs URL or raw ID."""
    url_or_id = url_or_id.strip()
    for pattern in (
        r"/d/([a-zA-Z0-9_-]{15,})",
        r"/folders/([a-zA-Z0-9_-]{15,})",
        r"[?&]id=([a-zA-Z0-9_-]{15,})",
    ):
        match = re.search(pattern, url_or_id)
        if match:
            return match.group(1)
    return url_or_id


def load_profile() -> dict:
    if PROFILE_PATH.exists():
        return json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
    return {}


def save_profile(profile: dict) -> None:
    PROFILE_PATH.parent.mkdir(parents=True, exist_ok=True)
    PROFILE_PATH.write_text(json.dumps(profile, indent=2) + "\n", encoding="utf-8")


def get_webhook_url(override_url: Optional[str] = None) -> str:
    profile = load_profile()
    gd_cfg = profile.setdefault("google_drive", {})
    if override_url:
        gd_cfg["apps_script_webhook_url"] = override_url.strip()
        save_profile(profile)
    url = gd_cfg.get("apps_script_webhook_url", "").strip()
    if not url:
        raise ValueError(
            "No Apps Script Web App URL configured yet in master/profile.json. "
            "Run with --set-webhook <URL> to save it."
        )
    return url


def call_webhook_get(params: Dict[str, str], webhook_url: Optional[str] = None) -> dict:
    base_url = get_webhook_url(webhook_url)
    qs = urllib.parse.urlencode(params)
    sep = "&" if "?" in base_url else "?"
    full_url = f"{base_url}{sep}{qs}"
    req = urllib.request.Request(full_url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=45) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        try:
            return json.loads(raw)
        except json.JSONDecodeError as e:
            raise RuntimeError(f"Webhook returned non-JSON response (check deployment permissions): {raw[:300]}") from e


def docx_bytes_to_markdown(docx_bytes: bytes, temp_path: Path) -> str:
    temp_path.write_bytes(docx_bytes)
    return docx_to_markdown(temp_path)


def docx_to_markdown(docx_path: Path) -> str:
    """Pure-Python .docx to Markdown converter."""
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    with zipfile.ZipFile(docx_path, "r") as zf:
        xml_bytes = zf.read("word/document.xml")

    root = ET.fromstring(xml_bytes)
    body = root.find("w:body", ns)
    if body is None:
        return ""

    md_lines: List[str] = []
    for p in body.findall("w:p", ns):
        style_id = ""
        is_list = False
        pPr = p.find("w:pPr", ns)
        if pPr is not None:
            pStyle = pPr.find("w:pStyle", ns)
            if pStyle is not None:
                style_id = pStyle.attrib.get(f"{{{ns['w']}}}val", "")
            numPr = pPr.find("w:numPr", ns)
            if numPr is not None:
                is_list = True

        runs_text: List[str] = []
        for r in p.findall(".//w:r", ns):
            t_el = r.find("w:t", ns)
            if t_el is None or not t_el.text:
                continue
            txt = t_el.text
            rPr = r.find("w:rPr", ns)
            bold = rPr is not None and rPr.find("w:b", ns) is not None
            italic = rPr is not None and rPr.find("w:i", ns) is not None
            if bold and txt.strip():
                txt = f"**{txt.strip()}**" if txt == txt.strip() else txt
            elif italic and txt.strip():
                txt = f"*{txt.strip()}*" if txt == txt.strip() else txt
            runs_text.append(txt)

        line = "".join(runs_text).strip()
        if not line:
            continue

        style_lower = style_id.lower()
        if "title" in style_lower or style_lower == "heading1":
            md_lines.append(f"# {line.replace('**', '')}")
            md_lines.append("")
        elif style_lower == "heading2":
            md_lines.append("")
            md_lines.append(f"## {line.replace('**', '')}")
        elif style_lower in ("heading3", "subtitle"):
            md_lines.append(f"### {line.replace('**', '')}")
        elif is_list or line.startswith(("•", "●", "○", "▪", "- ")):
            clean_bullet = re.sub(r"^[•●○▪\-]\s*", "", line)
            md_lines.append(f"- {clean_bullet}")
        else:
            md_lines.append(line)
            md_lines.append("")

    return "\n".join(md_lines).strip() + "\n"


def list_drive_folder(folder_url_or_id: str) -> List[dict]:
    folder_id = extract_drive_id(folder_url_or_id)
    profile = load_profile()
    profile.setdefault("google_drive", {})["target_drive_folder_id"] = folder_id
    save_profile(profile)

    data = call_webhook_get({"action": "list_folder", "folderId": folder_id})
    if not data.get("ok"):
        raise RuntimeError(f"Drive list_folder error: {data.get('error')}")
    return data.get("files", [])


def search_drive(query: str = "") -> List[dict]:
    data = call_webhook_get({"action": "search", "query": query})
    if not data.get("ok"):
        raise RuntimeError(f"Drive search error: {data.get('error')}")
    return data.get("files", [])


def pull_single_file_to_dir(file_id: str, dest_dir: Path) -> Optional[Path]:
    """Pull a single Google Doc, .docx, .pdf, or text file from Drive into dest_dir."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    data = call_webhook_get({"action": "pull", "docId": file_id})
    if not data.get("ok"):
        print(f"  [skip] Could not pull {file_id}: {data.get('error')}")
        return None

    name = data.get("name", file_id)
    safe_stem = re.sub(r"[^a-zA-Z0-9._-]+", "_", name).strip("_")

    if data.get("markdown"):
        out_path = dest_dir / f"{safe_stem}.md"
        header = (
            f"<!-- Drive File: {name} | ID: {file_id} | Last Updated: {data.get('updated', '')} -->\n\n"
        )
        out_path.write_text(header + data["markdown"].strip() + "\n", encoding="utf-8")
        return out_path

    if data.get("base64"):
        raw_bytes = base64.b64decode(data["base64"])
        mime = data.get("mimeType", "")
        if "wordprocessingml" in mime or name.lower().endswith(".docx"):
            docx_path = dest_dir / (safe_stem if safe_stem.lower().endswith(".docx") else f"{safe_stem}.docx")
            docx_path.write_bytes(raw_bytes)
            try:
                md_text = docx_to_markdown(docx_path)
                md_path = dest_dir / f"{docx_path.stem}.md"
                header = f"<!-- Drive DOCX: {name} | ID: {file_id} | Last Updated: {data.get('updated', '')} -->\n\n"
                md_path.write_text(header + md_text, encoding="utf-8")
                return md_path
            except Exception:
                return docx_path
        elif "pdf" in mime or name.lower().endswith(".pdf"):
            pdf_path = dest_dir / (safe_stem if safe_stem.lower().endswith(".pdf") else f"{safe_stem}.pdf")
            pdf_path.write_bytes(raw_bytes)
            return pdf_path
        else:
            out_path = dest_dir / safe_stem
            out_path.write_bytes(raw_bytes)
            return out_path

    return None


def pull_master_from_google_doc(doc_url_or_id: Optional[str] = None) -> Path:
    """Pull the Master Resume from Google Drive into master/master-resume.md."""
    profile = load_profile()
    gd_cfg = profile.setdefault("google_drive", {})

    if doc_url_or_id:
        doc_id = extract_drive_id(doc_url_or_id)
        gd_cfg["master_resume_doc_id"] = doc_id
        gd_cfg["master_resume_url"] = (
            doc_url_or_id if doc_url_or_id.startswith("http") else f"https://docs.google.com/document/d/{doc_id}/edit"
        )
        save_profile(profile)
    else:
        doc_id = gd_cfg.get("master_resume_doc_id", "").strip()

    if not doc_id:
        raise ValueError("No Google Doc ID provided. Pass --doc <Google-Doc-URL-or-ID>.")

    webhook_url = gd_cfg.get("apps_script_webhook_url", "").strip()
    md_content = ""

    if webhook_url:
        data = call_webhook_get({"action": "pull", "docId": doc_id})
        if data.get("ok") and data.get("markdown"):
            md_content = data["markdown"]
        elif data.get("ok") and data.get("base64"):
            raw_bytes = base64.b64decode(data["base64"])
            tmp_docx = DRIVE_CONTEXT_DIR / "_tmp_master.docx"
            DRIVE_CONTEXT_DIR.mkdir(parents=True, exist_ok=True)
            md_content = docx_bytes_to_markdown(raw_bytes, tmp_docx)

    if not md_content:
        export_md_url = f"https://docs.google.com/document/d/{doc_id}/export?format=md"
        req = urllib.request.Request(export_md_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            if not raw.lstrip().lower().startswith("<!doctype html") and "<html" not in raw[:300].lower():
                md_content = raw

    if not md_content:
        raise RuntimeError("Could not pull Master Resume content. Check the Doc ID or Apps Script webhook.")

    MASTER_MD_PATH.parent.mkdir(parents=True, exist_ok=True)
    MASTER_MD_PATH.write_text(md_content.strip() + "\n", encoding="utf-8")

    prefix = get_candidate_file_prefix()
    build_single_markdown(
        MASTER_MD_PATH,
        ROOT_DIR / "master" / "exports",
        base_name=f"{prefix}_Master_Resume",
    )
    return MASTER_MD_PATH


def push_markdown_to_drive(title: str, md_path: Path, folder_id: str = "") -> dict:
    """Push any Markdown document to Google Drive as a native Google Doc."""
    webhook_url = get_webhook_url()
    payload = {
        "action": "push",
        "folderId": folder_id,
        "title": title,
        "filename": md_path.name,
        "markdown": md_path.read_text(encoding="utf-8"),
    }
    req = urllib.request.Request(
        webhook_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        return json.loads(resp.read().decode("utf-8"))


def push_master_and_tracks_to_drive() -> dict:
    """Push the canonical Master Resume V3 and all role-specific track resumes to Google Drive."""
    profile = load_profile()
    gd_cfg = profile.setdefault("google_drive", {})
    folder_id = gd_cfg.get("target_drive_folder_id", "").strip()

    prefix = get_candidate_file_prefix()
    master_title = f"{prefix}_Master_Resume_V3"
    docs_to_push = [
        (master_title, MASTER_MD_PATH),
        (f"{prefix}_SRE_CloudOps_Resume", ROOT_DIR / "master" / "tracks" / "sre-cloudops-resume.md"),
        (f"{prefix}_QA_Release_Leadership_Resume", ROOT_DIR / "master" / "tracks" / "qa-release-leadership-resume.md"),
        (f"{prefix}_EdTech_Integration_Resume", ROOT_DIR / "master" / "tracks" / "edtech-integration-resume.md"),
        (f"{prefix}_Director_of_Tech_Resume", ROOT_DIR / "master" / "tracks" / "director-of-tech-resume.md"),
    ]
    pushed = {}
    for title, path in docs_to_push:
        if not path.exists():
            continue
        print(f"Pushing {title} to Google Drive...")
        res = push_markdown_to_drive(title, path, folder_id=folder_id)
        if res.get("ok") and res.get("url"):
            pushed[title] = {"id": res.get("id"), "url": res.get("url")}
            print(f"  -> Created Google Doc: {res.get('url')}")
            if title == master_title:
                gd_cfg["master_resume_doc_id"] = res.get("id", "")
                gd_cfg["master_resume_url"] = res.get("url", "")
        else:
            print(f"  [error] {res}")
    gd_cfg["synced_track_docs"] = pushed
    save_profile(profile)
    return pushed


def push_application_to_drive(slug: str) -> dict:
    """Push tailored resume and cover letter for an application back to Google Drive as native Google Docs."""
    profile = load_profile()
    gd_cfg = profile.get("google_drive", {})
    webhook_url = get_webhook_url()
    folder_id = gd_cfg.get("target_drive_folder_id", "").strip()

    built = build_application_docs(slug)
    app_dir = ROOT_DIR / "applications" / slug
    uploaded_urls = {}

    for doc_type, paths in built.items():
        docx_file = Path(paths["docx"])
        md_file = app_dir / ("resume.md" if doc_type == "resume" else "cover-letter.md")
        payload = {
            "action": "push",
            "folderId": folder_id,
            "title": f"{slug} - {docx_file.stem}",
            "filename": docx_file.name,
            "markdown": md_file.read_text(encoding="utf-8"),
        }
        req = urllib.request.Request(
            webhook_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=45) as resp:
            res_data = json.loads(resp.read().decode("utf-8"))
            if res_data.get("url"):
                uploaded_urls[doc_type] = res_data["url"]
    return uploaded_urls


def trash_drive_file(url_or_id: str) -> dict:
    """Move a Google Drive file/doc to Trash via the Apps Script webhook."""
    raw = (url_or_id or "").strip()
    if not raw:
        return {"ok": False, "skipped": True, "reason": "Empty URL/ID"}
    m = re.search(r"(?:/d/|id=)([A-Za-z0-9_-]{15,})", raw)
    file_id = m.group(1) if m else raw
    profile = load_profile()
    webhook_url = profile.get("google_drive", {}).get("apps_script_webhook_url", "").strip()
    if not webhook_url:
        return {"ok": False, "skipped": True, "reason": "No webhook configured"}
    try:
        req = urllib.request.Request(
            webhook_url,
            data=json.dumps({"action": "trash_file", "fileId": file_id}).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        return {"ok": False, "error": str(exc), "fileId": file_id}


APPS_SCRIPT_CODE = """// ============================================================================
// Google Drive Bridge for Job Search Command Center
// Setup (60 seconds):
//   1. Go to https://script.google.com -> Click "+ New project"
//   2. Replace the code in Code.gs with this entire file and press Cmd+S to save
//   3. Click "Deploy" (top right) -> "New deployment"
//   4. Select type (gear icon) -> "Web app"
//   5. Set "Execute as": "Me"
//   6. Set "Who has access": "Anyone"
//   7. Click "Deploy", authorize access to your Drive/Docs, and copy the Web App URL!
// ============================================================================

function docToMarkdown_(doc) {
  var body = doc.getBody();
  var md = [];
  for (var i = 0; i < body.getNumChildren(); i++) {
    var child = body.getChild(i);
    var type = child.getType();
    if (type == DocumentApp.ElementType.PARAGRAPH) {
      var p = child.asParagraph();
      var text = p.getText().trim();
      if (!text) continue;
      var heading = p.getHeading();
      if (heading == DocumentApp.ParagraphHeading.TITLE || heading == DocumentApp.ParagraphHeading.HEADING1) {
        md.push("# " + text + "\\n");
      } else if (heading == DocumentApp.ParagraphHeading.HEADING2) {
        md.push("\\n## " + text);
      } else if (heading == DocumentApp.ParagraphHeading.HEADING3 || heading == DocumentApp.ParagraphHeading.SUBTITLE) {
        md.push("### " + text);
      } else {
        md.push(text + "\\n");
      }
    } else if (type == DocumentApp.ElementType.LIST_ITEM) {
      var li = child.asListItem();
      md.push("- " + li.getText().trim());
    } else if (type == DocumentApp.ElementType.TABLE) {
      var table = child.asTable();
      for (var r = 0; r < table.getNumRows(); r++) {
        var row = table.getRow(r);
        var cells = [];
        for (var c = 0; c < row.getNumCells(); c++) {
          var cellText = row.getCell(c).getText().trim().replace(/\\n+/g, " ");
          if (cellText) cells.push(cellText);
        }
        if (cells.length) md.push(cells.join(" | ") + "\\n");
      }
    }
  }
  return md.join("\\n");
}

function fileInfo_(f) {
  return {
    id: f.getId(),
    name: f.getName(),
    mimeType: f.getMimeType(),
    url: f.getUrl(),
    updated: f.getLastUpdated().toISOString()
  };
}

function doGet(e) {
  try {
    var action = (e.parameter.action || "pull").toLowerCase();

    if (action === "list_folder") {
      var folderId = e.parameter.folderId;
      var folder = folderId ? DriveApp.getFolderById(folderId) : DriveApp.getRootFolder();
      var out = [];
      var files = folder.getFiles();
      while (files.hasNext() && out.length < 200) {
        out.push(fileInfo_(files.next()));
      }
      var subs = folder.getFolders();
      while (subs.hasNext()) {
        var sf = subs.next();
        out.push({ id: sf.getId(), name: sf.getName(), mimeType: "application/vnd.google-apps.folder", url: sf.getUrl(), updated: sf.getLastUpdated().toISOString() });
        var subFiles = sf.getFiles();
        while (subFiles.hasNext() && out.length < 200) {
          var sfFile = fileInfo_(subFiles.next());
          sfFile.folderName = sf.getName();
          out.push(sfFile);
        }
      }
      return jsonOut_({ ok: true, folderName: folder.getName(), files: out });
    }

    if (action === "search") {
      var q = e.parameter.query || "resume";
      var searchExpr = "trashed = false and title contains '" + q.replace(/'/g, "\\\\'") + "'";
      var iter = DriveApp.searchFiles(searchExpr);
      var matches = [];
      while (iter.hasNext() && matches.length < 100) {
        matches.push(fileInfo_(iter.next()));
      }
      return jsonOut_({ ok: true, files: matches });
    }

    // Default: action === "pull"
    var docId = e.parameter.docId;
    var file = DriveApp.getFileById(docId);
    var mime = file.getMimeType();
    if (mime === "application/vnd.google-apps.document") {
      var doc = DocumentApp.openById(docId);
      return jsonOut_({
        ok: true,
        id: docId,
        name: file.getName(),
        mimeType: mime,
        updated: file.getLastUpdated().toISOString(),
        markdown: docToMarkdown_(doc)
      });
    } else {
      var blob = file.getBlob();
      return jsonOut_({
        ok: true,
        id: docId,
        name: file.getName(),
        mimeType: mime,
        updated: file.getLastUpdated().toISOString(),
        base64: Utilities.base64Encode(blob.getBytes())
      });
    }
  } catch (err) {
    return jsonOut_({ ok: false, error: String(err) });
  }
}

function doPost(e) {
  try {
    var data = JSON.parse(e.postData.contents);
    var doc = DocumentApp.create(data.title || "Tailored Document");
    var body = doc.getBody();
    body.clear();
    var lines = (data.markdown || "").split("\\n");
    for (var i = 0; i < lines.length; i++) {
      var line = lines[i].trim();
      if (!line) continue;
      if (line.indexOf("# ") === 0) {
        body.appendParagraph(line.substring(2)).setHeading(DocumentApp.ParagraphHeading.HEADING1);
      } else if (line.indexOf("## ") === 0) {
        body.appendParagraph(line.substring(3)).setHeading(DocumentApp.ParagraphHeading.HEADING2);
      } else if (line.indexOf("### ") === 0) {
        body.appendParagraph(line.substring(4)).setHeading(DocumentApp.ParagraphHeading.HEADING3);
      } else if (line.indexOf("- ") === 0 || line.indexOf("* ") === 0) {
        body.appendListItem(line.substring(2).replace(/\\*\\*/g, "")).setGlyphType(DocumentApp.GlyphType.BULLET);
      } else {
        body.appendParagraph(line.replace(/\\*\\*/g, ""));
      }
    }
    doc.saveAndClose();
    if (data.folderId) {
      var file = DriveApp.getFileById(doc.getId());
      DriveApp.getFolderById(data.folderId).addFile(file);
    }
    return jsonOut_({ ok: true, id: doc.getId(), url: doc.getUrl() });
  } catch (err) {
    return jsonOut_({ ok: false, error: String(err) });
  }
}

function jsonOut_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}
"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Google Drive Two-Way Sync & Historical Resume Importer.")
    parser.add_argument(
        "action",
        nargs="?",
        choices=["set-webhook", "list-folder", "search", "pull-all", "pull-master", "push", "push-master", "import-docx", "sync-context"],
        help="Action to execute",
    )
    parser.add_argument("--url", help="Apps Script Web App URL (for set-webhook)")
    parser.add_argument("--folder", help="Google Drive Folder URL or ID (for list-folder / pull-all)")
    parser.add_argument("--query", default="resume", help="Search query for search action")
    parser.add_argument("--doc", help="Google Doc URL or ID (for pull-master or single file pull)")
    parser.add_argument("--app", help="Application slug (for push)")
    parser.add_argument("--file", help="Path to local .docx file (for import-docx)")
    parser.add_argument("--print-apps-script", action="store_true", help="Print the Google Apps Script code")
    args = parser.parse_args()

    if args.print_apps_script:
        print(APPS_SCRIPT_CODE)
        return

    if args.action == "set-webhook":
        if not args.url:
            raise SystemExit("Please pass --url <APPS_SCRIPT_WEB_APP_URL>")
        url = get_webhook_url(args.url)
        print(f"Saved Apps Script Web App URL in master/profile.json:\n  {url}")
    elif args.action == "sync-context":
        queries = ["resume", "cover letter", "cover_letter", "Cover Letter", "CV"]
        try:
            cand_name = str((load_profile().get("candidate") or {}).get("name") or "").strip()
            if cand_name and cand_name.lower() != "your name":
                last_name = cand_name.split()[-1]
                if len(last_name) >= 3:
                    queries.append(last_name)
        except Exception:
            pass
        seen_ids = {}
        for q in queries:
            print(f"Searching Drive for '{q}'...")
            for f in search_drive(q):
                fid = f.get("id")
                name_lower = f.get("name", "").lower()
                if any(skip in name_lower for skip in ("resumeexample", "sample_resume", "template")):
                    continue
                if f.get("mimeType") == "application/vnd.google-apps.folder":
                    print(f"  Found folder: {f.get('name')} ({fid}) - listing contents...")
                    try:
                        for subf in list_drive_folder(fid):
                            sfid = subf.get("id")
                            sname_lower = subf.get("name", "").lower()
                            if sfid and subf.get("mimeType") != "application/vnd.google-apps.folder":
                                if not any(skip in sname_lower for skip in ("resumeexample", "sample_resume", "template")):
                                    seen_ids[sfid] = subf
                    except Exception as e:
                        print(f"    Could not list folder {fid}: {e}")
                    continue
                if fid:
                    seen_ids[fid] = f
        DRIVE_CONTEXT_DIR.mkdir(parents=True, exist_ok=True)
        print(f"\nFound {len(seen_ids)} unique candidate files. Pulling into {DRIVE_CONTEXT_DIR}...")
        for fid, f in sorted(seen_ids.items(), key=lambda kv: kv[1].get("updated", ""), reverse=True):
            upd = (f.get("updated") or "")[:10]
            name = f.get("name", fid)
            print(f"  Pulling [{upd}] {name} ({fid})...")
            out = pull_single_file_to_dir(fid, DRIVE_CONTEXT_DIR)
            if out:
                dated_name = f"{upd}_{fid[:6]}_{out.name}"
                dated_path = out.parent / dated_name
                out.rename(dated_path)
                print(f"    -> {dated_path.name}")
        # Also pull configured Master Resume doc into master/master-resume.md if present
        prof_cfg = load_profile()
        master_doc_id = str((prof_cfg.get("google_drive") or {}).get("master_resume_doc_id") or "").strip()
        if master_doc_id and master_doc_id in seen_ids:
            print("\nSetting configured Master Resume doc as current master/master-resume.md...")
            pull_master_from_google_doc(master_doc_id)
            print("  -> Updated master/master-resume.md and rebuilt exports.")
    elif args.action == "list-folder":
        if not args.folder:
            raise SystemExit("Please pass --folder <DRIVE_FOLDER_URL_OR_ID>")
        files = list_drive_folder(args.folder)
        print(f"Found {len(files)} items in folder:")
        for f in files:
            print(f"  - [{f.get('mimeType')}] {f.get('name')} (ID: {f.get('id')})")
    elif args.action == "search":
        files = search_drive(args.query)
        print(f"Found {len(files)} matching files for '{args.query}':")
        for f in files:
            print(f"  - [{f.get('mimeType')}] {f.get('name')} (ID: {f.get('id')}, Updated: {f.get('updated')})")
    elif args.action == "pull-all":
        files = list_drive_folder(args.folder) if args.folder else search_drive(args.query)
        DRIVE_CONTEXT_DIR.mkdir(parents=True, exist_ok=True)
        pulled = 0
        for f in files:
            if f.get("mimeType") == "application/vnd.google-apps.folder":
                continue
            print(f"Pulling: {f.get('name')} ({f.get('id')})...")
            out = pull_single_file_to_dir(f["id"], DRIVE_CONTEXT_DIR)
            if out:
                print(f"  -> Saved to {out}")
                pulled += 1
        print(f"\nPulled {pulled} files into {DRIVE_CONTEXT_DIR}")
    elif args.action == "pull-master":
        path = pull_master_from_google_doc(args.doc)
        print(f"Successfully pulled Master Resume into: {path}")
    elif args.action == "import-docx":
        if not args.file:
            raise SystemExit("Please specify --file /path/to/resume.docx")
        md = docx_to_markdown(Path(args.file))
        MASTER_MD_PATH.write_text(md, encoding="utf-8")
        prefix = get_candidate_file_prefix()
        build_single_markdown(MASTER_MD_PATH, ROOT_DIR / "master" / "exports", base_name=f"{prefix}_Master_Resume")
        print(f"Converted {args.file} -> {MASTER_MD_PATH} and built PDF/DOCX exports.")
    elif args.action == "push":
        if not args.app:
            raise SystemExit("Please specify --app <application-slug>")
        urls = push_application_to_drive(args.app)
        print("Pushed to Google Drive:", json.dumps(urls, indent=2))
    elif args.action == "push-master":
        pushed = push_master_and_tracks_to_drive()
        print("\nSynced Master & Track Resumes to Google Drive:", json.dumps(pushed, indent=2))
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
