from __future__ import annotations
import base64
import json
import os
import queue
import tempfile
import threading
import uuid

from flask import Flask, Response, jsonify, render_template, request, stream_with_context

from scanner.checks.base import BaseCheck
from scanner.pdf_loader import PDFDocument
from scanner.scanner import Scanner

app = Flask(__name__)
_jobs: dict[str, queue.Queue] = {}


def _run_scan(
    job_id: str,
    pdf_path: str,
    skip_ai: bool,
    model: str,
    url: str,
) -> None:
    q = _jobs[job_id]
    try:
        scanner = Scanner(skip_ai=skip_ai, ollama_model=model, ollama_url=url)
        checks: list[BaseCheck] = scanner._build_checks()
        q.put({"type": "started", "total": len(checks)})

        results = []
        with PDFDocument.open(pdf_path) as doc:
            for i, check in enumerate(checks):
                try:
                    result = check.run(doc)
                except Exception as e:
                    result = check._error(f"Unexpected error: {e}")
                results.append(result)
                q.put({
                    "type": "check",
                    "index": i,
                    "id": result.id,
                    "name": result.name,
                    "status": result.status,
                    "message": result.message,
                    "standard": result.standard,
                    "goal": result.goal,
                    "ai_assessed": result.ai_assessed,
                    "has_locations": bool(result.details.get("locations")),
                })

            # Render pages (max 30 to keep payload manageable)
            n_pages = min(30, len(doc.fitz_doc))
            for pi in range(n_pages):
                png = doc.render_page_as_png(pi, dpi=120)
                b64 = base64.b64encode(png).decode("ascii")
                fitz_page = doc.fitz_doc[pi]
                q.put({
                    "type": "page",
                    "index": pi,
                    "total": n_pages,
                    "image": b64,
                    "width": fitz_page.rect.width,
                    "height": fitz_page.rect.height,
                })

        # Collect overlay locations from all checks
        overlays: list[dict] = []
        for result in results:
            for loc in result.details.get("locations", []):
                overlays.append({
                    "page": loc["page"] - 1,  # 0-indexed
                    "rect": loc["rect"],
                    "check_id": result.id,
                    "check_name": result.name,
                    "status": result.status,
                    "message": loc.get("message", result.message),
                    "level": loc.get("level"),  # "page" for whole-page dashed overlays
                })

        # AI synthesis
        synthesis = ""
        if not skip_ai:
            synthesis = scanner.synthesize(results)

        summary = {
            "total": len(results),
            "passed": sum(1 for r in results if r.status == "pass"),
            "failed": sum(1 for r in results if r.status == "fail"),
            "warnings": sum(1 for r in results if r.status == "warning"),
            "errors": sum(1 for r in results if r.status == "error"),
        }

        q.put({
            "type": "done",
            "overlays": overlays,
            "synthesis": synthesis,
            "summary": summary,
        })

    except Exception as e:
        q.put({"type": "error", "message": str(e)})
    finally:
        try:
            os.unlink(pdf_path)
        except OSError:
            pass


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/scan", methods=["POST"])
def scan_start():
    f = request.files.get("pdf")
    if not f or not f.filename.lower().endswith(".pdf"):
        return jsonify({"error": "Please upload a PDF file."}), 400

    skip_ai = request.form.get("skip_ai", "false").lower() == "true"
    model = request.form.get("model", "gemma4:e4b").strip() or "gemma4:e4b"
    url = request.form.get("url", "http://localhost:11434").strip()

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        f.save(tmp.name)
        tmp_path = tmp.name

    job_id = str(uuid.uuid4())
    _jobs[job_id] = queue.Queue()

    threading.Thread(
        target=_run_scan,
        args=(job_id, tmp_path, skip_ai, model, url),
        daemon=True,
    ).start()

    return jsonify({"job_id": job_id})


@app.route("/stream/<job_id>")
def stream(job_id: str):
    if job_id not in _jobs:
        return jsonify({"error": "Job not found"}), 404

    q = _jobs[job_id]

    @stream_with_context
    def generate():
        while True:
            msg = q.get()
            yield f"data: {json.dumps(msg)}\n\n"
            if msg.get("type") in ("done", "error"):
                break
        _jobs.pop(job_id, None)

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


if __name__ == "__main__":
    app.run(debug=True, port=5050, threaded=True)
