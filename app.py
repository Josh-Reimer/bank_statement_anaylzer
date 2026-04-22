"""
Web UI: drag-and-drop PDF upload; returns extracted text as JSON.
"""

from __future__ import annotations

import os

from flask import Flask, jsonify, render_template, request

from pdf_text import extract_pdf_text, extract_pdf_transactions

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = int(
    os.environ.get("MAX_UPLOAD_MB", "50"),
) * 1024 * 1024


@app.route("/")
def index():
    return render_template("index.html")


@app.post("/extract")
def extract():
    files = request.files.getlist("files")
    if not files or all(f.filename == "" for f in files):
        return jsonify(error="No files uploaded"), 400

    results = []
    for f in files:
        if not f or not f.filename:
            continue
        if not f.filename.lower().endswith(".pdf"):
            results.append(
                {
                    "filename": f.filename,
                    "ok": False,
                    "error": "Only .pdf files are accepted",
                }
            )
            continue
        data = f.read()
        r = extract_pdf_text(data)
        if r.method is None:
            results.append(
                {
                    "filename": f.filename,
                    "ok": False,
                    "error": "; ".join(r.warnings) if r.warnings else "Extraction failed",
                }
            )
        else:
            tx = extract_pdf_transactions(data)
            results.append(
                {
                    "filename": f.filename,
                    "ok": True,
                    "text": r.text,
                    "method": r.method,
                    "page_count": r.page_count,
                    "warnings": list(dict.fromkeys(r.warnings + tx.warnings)),
                    "transactions": tx.transactions,
                }
            )

    return jsonify(results=results)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8765"))
    app.run(host="127.0.0.1", port=port, debug=True)
