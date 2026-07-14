from flask import Flask, request, jsonify, send_file
from flask_cors import CORS
import yt_dlp
import os
import uuid
import threading
import time
import glob

app = Flask(__name__)
CORS(app)  # Blogger (alag domain) se API call karne dene ke liye zaroori

DOWNLOAD_DIR = os.path.join(os.path.dirname(__file__), "downloads")
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

JOBS = {}

# Render "Secret Files" automatically mount at /etc/secrets/<filename>
# Isay GitHub mein kabhi commit na karein - ye account access deta hai.
COOKIES_PATH = "/etc/secrets/cookies.txt"


def _cookie_opts():
    """Agar secret cookies file mojood hai to yt-dlp ke liye options return karta hai."""
    if os.path.exists(COOKIES_PATH):
        return {"cookiefile": COOKIES_PATH}
    return {}


def _cleanup_old_files():
    """Purani downloaded files hata dein taake server ki storage bhar na jaye."""
    while True:
        time.sleep(600)
        now = time.time()
        for f in glob.glob(os.path.join(DOWNLOAD_DIR, "*")):
            if os.path.isfile(f) and now - os.path.getmtime(f) > 1800:
                try:
                    os.remove(f)
                except OSError:
                    pass


threading.Thread(target=_cleanup_old_files, daemon=True).start()


@app.route("/")
def index():
    return jsonify({"status": "ok", "message": "YouTube downloader API chal rahi hai"})


@app.route("/api/formats", methods=["POST"])
def get_formats():
    data = request.get_json(force=True)
    url = (data or {}).get("url", "").strip()
    if not url:
        return jsonify({"error": "URL zaroori hai"}), 400

    try:
        ydl_opts = {"quiet": True, "no_warnings": True, "skip_download": True, **_cookie_opts()}
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)

        title = info.get("title", "video")
        thumbnail = info.get("thumbnail")
        duration = info.get("duration")

        seen = {}
        for f in info.get("formats", []):
            height = f.get("height")
            ext = f.get("ext")
            vcodec = f.get("vcodec")
            acodec = f.get("acodec")
            filesize = f.get("filesize") or f.get("filesize_approx")

            if vcodec != "none" and height:
                key = f"{height}p"
                has_audio = acodec != "none"
                if key not in seen or (has_audio and not seen[key]["has_audio"]):
                    seen[key] = {
                        "format_id": f.get("format_id"),
                        "label": f"{height}p" + (" (video+audio)" if has_audio else " (video only)"),
                        "ext": ext,
                        "filesize": filesize,
                        "has_audio": has_audio,
                        "height": height,
                    }

        qualities = sorted(seen.values(), key=lambda x: x["height"], reverse=True)

        result = {
            "title": title,
            "thumbnail": thumbnail,
            "duration": duration,
            "qualities": [
                {"format_id": "best", "label": "Best available quality (auto)", "ext": "mp4"}
            ] + [
                {"format_id": q["format_id"], "label": q["label"], "ext": q["ext"], "filesize": q["filesize"]}
                for q in qualities
            ] + [
                {"format_id": "audio", "label": "Audio only (MP3)", "ext": "mp3"}
            ],
        }
        return jsonify(result)

    except Exception as e:
        return jsonify({"error": f"Video info nahi mil saki: {str(e)}"}), 500


def _progress_hook(job_id):
    def hook(d):
        job = JOBS.get(job_id)
        if not job:
            return
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            downloaded = d.get("downloaded_bytes", 0)
            if total:
                job["percent"] = round(downloaded / total * 100, 1)
            job["status"] = "downloading"
        elif d["status"] == "finished":
            job["status"] = "processing"
    return hook


def _run_download(job_id, url, format_id):
    job = JOBS[job_id]
    out_template = os.path.join(DOWNLOAD_DIR, f"{job_id}.%(ext)s")

    if format_id == "audio":
        ydl_opts = {
            "format": "bestaudio/best",
            "outtmpl": out_template,
            "postprocessors": [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }],
            "progress_hooks": [_progress_hook(job_id)],
            "quiet": True,
            "no_warnings": True,
            **_cookie_opts(),
        }
    elif format_id == "best":
        ydl_opts = {
            "format": "bestvideo+bestaudio/best",
            "merge_output_format": "mp4",
            "outtmpl": out_template,
            "progress_hooks": [_progress_hook(job_id)],
            "quiet": True,
            "no_warnings": True,
            **_cookie_opts(),
        }
    else:
        ydl_opts = {
            "format": f"{format_id}+bestaudio/best",
            "merge_output_format": "mp4",
            "outtmpl": out_template,
            "progress_hooks": [_progress_hook(job_id)],
            "quiet": True,
            "no_warnings": True,
            **_cookie_opts(),
        }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            filename = ydl.prepare_filename(info)
            if format_id == "audio":
                filename = os.path.splitext(filename)[0] + ".mp3"
            elif not filename.endswith(".mp4"):
                base = os.path.splitext(filename)[0]
                candidate = base + ".mp4"
                if os.path.exists(candidate):
                    filename = candidate

        job["status"] = "done"
        job["percent"] = 100
        job["filename"] = os.path.basename(filename)
    except Exception as e:
        job["status"] = "error"
        job["error"] = str(e)


@app.route("/api/download", methods=["POST"])
def start_download():
    data = request.get_json(force=True)
    url = (data or {}).get("url", "").strip()
    format_id = (data or {}).get("format_id", "best")

    if not url:
        return jsonify({"error": "URL zaroori hai"}), 400

    job_id = uuid.uuid4().hex
    JOBS[job_id] = {"status": "starting", "percent": 0, "filename": None}

    thread = threading.Thread(target=_run_download, args=(job_id, url, format_id), daemon=True)
    thread.start()

    return jsonify({"job_id": job_id})


@app.route("/api/progress/<job_id>")
def progress(job_id):
    job = JOBS.get(job_id)
    if not job:
        return jsonify({"error": "Job nahi mila"}), 404
    return jsonify(job)


@app.route("/api/file/<job_id>")
def get_file(job_id):
    job = JOBS.get(job_id)
    if not job or job.get("status") != "done":
        return jsonify({"error": "File abhi ready nahi"}), 400
    path = os.path.join(DOWNLOAD_DIR, job["filename"])
    return send_file(path, as_attachment=True, download_name=job["filename"])


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
