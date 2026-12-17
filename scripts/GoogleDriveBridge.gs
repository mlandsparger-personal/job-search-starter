// ============================================================================
// Google Drive + Gmail Bridge for Job Search Command Center (v3)
// Capabilities:
//   - Google Drive & Docs: search, list_folder, pull, push (create or update)
//   - Gmail Inbox Sync: gmail_search (finds job applications, confirmations,
//     recruiter replies, interview invites, assessments, offers, rejections)
//   - Gmail Outbound & Drafts: gmail_send and gmail_draft (sends or creates
//     drafts with PDF/DOCX resume & cover letter attachments!)
//
// How to Update Your Existing Apps Script Deployment (20 seconds):
//   1. Open your project at https://script.google.com
//   2. Replace Code.gs with this file and press Cmd+S to save
//   3. Click "▷ Run" in the top toolbar once if prompted to authorize Gmail send/compose
//   4. Click "Deploy" -> "Manage deployments" -> Click the Pencil (Edit) icon
//      -> Under "Version", choose "New version" -> Click "Deploy"
//      (This keeps your exact same Web App URL!)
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
        md.push("# " + text + "\n");
      } else if (heading == DocumentApp.ParagraphHeading.HEADING2) {
        md.push("\n## " + text);
      } else if (heading == DocumentApp.ParagraphHeading.HEADING3 || heading == DocumentApp.ParagraphHeading.SUBTITLE) {
        md.push("### " + text);
      } else {
        md.push(text + "\n");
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
          var cellText = row.getCell(c).getText().trim().replace(/\n+/g, " ");
          if (cellText) cells.push(cellText);
        }
        if (cells.length) md.push(cells.join(" | ") + "\n");
      }
    }
  }
  return md.join("\n");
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

function searchGmailMessages_(query, maxThreads) {
  var limit = Math.min(Number(maxThreads || 40), 75);
  var threads = GmailApp.search(query, 0, limit);
  var results = [];
  for (var i = 0; i < threads.length; i++) {
    var thread = threads[i];
    var threadId = thread.getId();
    var msgs = thread.getMessages();
    for (var m = 0; m < msgs.length; m++) {
      var msg = msgs[m];
      var plain = "";
      try {
        plain = (msg.getPlainBody() || "").substring(0, 4000);
      } catch (e) {
        plain = "";
      }
      results.push({
        id: msg.getId(),
        threadId: threadId,
        subject: msg.getSubject() || "(No Subject)",
        from: msg.getFrom() || "",
        to: msg.getTo() || "",
        date: msg.getDate().toISOString(),
        snippet: plain.substring(0, 280).replace(/\s+/g, " ").trim(),
        body: plain,
        gmailUrl: "https://mail.google.com/mail/u/0/#inbox/" + threadId
      });
    }
  }
  return results;
}

function buildAttachmentBlobs_(attachments) {
  var blobs = [];
  if (!attachments || !attachments.length) return blobs;
  for (var i = 0; i < attachments.length; i++) {
    var att = attachments[i];
    if (!att || !att.base64) continue;
    var bytes = Utilities.base64Decode(att.base64);
    var mime = att.mimeType || "application/pdf";
    var name = att.filename || ("attachment_" + (i + 1) + ".pdf");
    blobs.push(Utilities.newBlob(bytes, mime, name));
  }
  return blobs;
}

function doGet(e) {
  try {
    var action = (e.parameter.action || "pull").toLowerCase();

    if (action === "gmail_search") {
      var q = e.parameter.query || 'newer_than:30d ("thank you for applying" OR "application received" OR "your application" OR "interview" OR "phone screen" OR from:greenhouse.io OR from:lever.co OR from:myworkdayjobs.com OR from:myworkday.com OR from:ashbyhq.com OR from:icims.com OR from:smartrecruiters.com)';
      var maxThreads = e.parameter.maxThreads || "40";
      var messages = searchGmailMessages_(q, maxThreads);
      return jsonOut_({ ok: true, query: q, count: messages.length, messages: messages });
    }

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
      var searchExpr = "trashed = false and title contains '" + q.replace(/'/g, "\\'") + "'";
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
    var action = (data.action || "push").toLowerCase();

    if (action === "gmail_send") {
      var to = data.to || "";
      var subject = data.subject || "";
      var bodyText = data.body || "";
      var options = {
        name: data.senderName || "Your Name"
      };
      var blobs = buildAttachmentBlobs_(data.attachments || []);
      if (blobs.length) {
        options.attachments = blobs;
      }
      if (data.htmlBody) {
        options.htmlBody = data.htmlBody;
      }
      GmailApp.sendEmail(to, subject, bodyText, options);
      return jsonOut_({
        ok: true,
        mode: "sent",
        to: to,
        subject: subject,
        attachmentCount: blobs.length
      });
    }

    if (action === "gmail_draft") {
      var draftTo = data.to || "";
      var draftSubject = data.subject || "";
      var draftBody = data.body || "";
      var draftOptions = {};
      var draftBlobs = buildAttachmentBlobs_(data.attachments || []);
      if (draftBlobs.length) {
        draftOptions.attachments = draftBlobs;
      }
      if (data.htmlBody) {
        draftOptions.htmlBody = data.htmlBody;
      }
      var draft = GmailApp.createDraft(draftTo, draftSubject, draftBody, draftOptions);
      var msg = draft.getMessage();
      return jsonOut_({
        ok: true,
        mode: "draft",
        draftId: draft.getId(),
        messageId: msg ? msg.getId() : "",
        gmailUrl: "https://mail.google.com/mail/u/0/#drafts",
        to: draftTo,
        subject: draftSubject,
        attachmentCount: draftBlobs.length
      });
    }

    if (action === "trash_file") {
      var fileId = data.fileId || "";
      if (!fileId) {
        return jsonOut_({ ok: false, error: "Missing fileId" });
      }
      DriveApp.getFileById(fileId).setTrashed(true);
      return jsonOut_({ ok: true, trashed: true, fileId: fileId });
    }

    if (action === "append_sheet_rows") {
      var sheetId = String(data.sheetId || "").trim();
      var tabName = String(data.tabName || "Command Center Feed").trim();
      var headers = Array.isArray(data.headers) ? data.headers : [];
      var rows = Array.isArray(data.rows) ? data.rows : [];
      var dedupeCols = Array.isArray(data.dedupeColIndices) ? data.dedupeColIndices : [11, 8];

      if (!sheetId) {
        return jsonOut_({ ok: false, error: "Missing sheetId" });
      }
      var ss = SpreadsheetApp.openById(sheetId);
      var sheet = ss.getSheetByName(tabName);
      var createdTab = false;
      if (!sheet) {
        sheet = ss.insertSheet(tabName);
        createdTab = true;
      }

      if (sheet.getLastRow() === 0 && headers.length > 0) {
        sheet.getRange(1, 1, 1, headers.length).setValues([headers]);
        sheet.setFrozenRows(1);
        sheet.getRange(1, 1, 1, headers.length)
          .setFontWeight("bold")
          .setBackground("#1e293b")
          .setFontColor("#f8fafc");
      }

      // Build deduplication set from existing rows (e.g. Job ID & Apply URL columns)
      var existingKeys = {};
      var lastRow = sheet.getLastRow();
      var lastCol = Math.max(sheet.getLastColumn(), headers.length, 1);
      if (lastRow > 1) {
        var existingVals = sheet.getRange(2, 1, lastRow - 1, lastCol).getValues();
        for (var r = 0; r < existingVals.length; r++) {
          for (var c = 0; c < dedupeCols.length; c++) {
            var idx = dedupeCols[c];
            if (idx >= 0 && idx < existingVals[r].length) {
              var keyVal = String(existingVals[r][idx] || "").trim().toLowerCase();
              if (keyVal) existingKeys[idx + ":" + keyVal] = true;
            }
          }
        }
      }

      var toAppend = [];
      var skipped = 0;
      for (var j = 0; j < rows.length; j++) {
        var row = rows[j];
        if (!Array.isArray(row) || row.length === 0) continue;
        var isDup = false;
        for (var k = 0; k < dedupeCols.length; k++) {
          var dIdx = dedupeCols[k];
          if (dIdx >= 0 && dIdx < row.length) {
            var val = String(row[dIdx] || "").trim().toLowerCase();
            if (val && existingKeys[dIdx + ":" + val]) {
              isDup = true;
              break;
            }
          }
        }
        if (isDup) {
          skipped++;
          continue;
        }
        for (var m = 0; m < dedupeCols.length; m++) {
          var mIdx = dedupeCols[m];
          if (mIdx >= 0 && mIdx < row.length) {
            var mVal = String(row[mIdx] || "").trim().toLowerCase();
            if (mVal) existingKeys[mIdx + ":" + mVal] = true;
          }
        }
        toAppend.push(row);
      }

      if (toAppend.length > 0) {
        var width = toAppend[0].length;
        var startRow = sheet.getLastRow() + 1;
        sheet.getRange(startRow, 1, toAppend.length, width).setValues(toAppend);
      }

      return jsonOut_({
        ok: true,
        tabName: tabName,
        createdTab: createdTab,
        sheetUrl: ss.getUrl() + "#gid=" + sheet.getSheetId(),
        appended: toAppend.length,
        skippedDuplicates: skipped,
        totalRows: Math.max(0, sheet.getLastRow() - 1)
      });
    }

    // Default: action === "push" (create/update Google Doc)
    var doc = data.docId ? DocumentApp.openById(data.docId) : DocumentApp.create(data.title || "Tailored Document");
    var body = doc.getBody();
    body.clear();
    var lines = (data.markdown || "").split("\n");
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
        body.appendListItem(line.substring(2).replace(/\*\*/g, "")).setGlyphType(DocumentApp.GlyphType.BULLET);
      } else {
        body.appendParagraph(line.replace(/\*\*/g, ""));
      }
    }
    doc.saveAndClose();
    if (data.folderId && !data.docId) {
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
