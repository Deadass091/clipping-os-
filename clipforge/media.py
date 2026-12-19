"""Ingest (rights-gated) and probe source media."""
import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from . import db, rights
from .config import MEDIA


def run(cmd, **kw):
    """Run a command; raise with stderr tail on failure."""
    p = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if p.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed ({p.returncode}): {p.stderr[-1500:]}")
    return p.stdout


@functools.lru_cache(maxsize=1)
def ffmpeg_major() -> int:
    m = re.search(r"ffmpeg version n?(\d+)", run(["ffmpeg", "-hide_banner", "-version"]))
    return int(m.group(1)) if m else 6


def filter_script_args(path) -> list[str]:
    """FFmpeg 7+ reads a filtergraph file with -/filter_complex; older builds use -filter_complex_script."""
    return ["-/filter_complex", str(path)] if ffmpeg_major() >= 7 else ["-filter_complex_script", str(path)]


def ff_path(path, cwd) -> str:
    """A path safe inside an FFmpeg filtergraph on Linux and Windows.
    Prefer a relative path (no drive colon); otherwise escape the colon and use forward slashes."""
    try:
        rel = os.path.relpath(path, cwd)
        if ":" not in rel:
            return rel.replace("\\", "/")
    except ValueError:     # different drive on Windows
        pass
    return "'" + Path(path).as_posix().replace(":", "\\:") + "'"


def probe(path) -> dict:
    out = json.loads(run(["ffprobe", "-v", "error", "-print_format", "json",
                          "-show_streams", "-show_format", str(path)]))
    v = next((s for s in out["streams"] if s["codec_type"] == "video"), None)
    a = next((s for s in out["streams"] if s["codec_type"] == "audio"), None)
    fps = None
    if v and v.get("avg_frame_rate", "0/0") != "0/0":
        n, d = v["avg_frame_rate"].split("/")
        fps = float(n) / float(d) if float(d) else None
    return {"duration": float(out["format"]["duration"]),
            "width": v and v["width"], "height": v and v["height"], "fps": fps,
            "has_audio": a is not None}


def sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ingest(source_id: int, local_file: str | None = None) -> int:
    """Copy a local file, or download the source URL, ONLY if rights are approved."""
    src = rights.check(source_id)          # raises RightsError if not cleared
    dest_dir = MEDIA / f"source_{source_id}"
    dest_dir.mkdir(parents=True, exist_ok=True)
    if local_file:
        dest = dest_dir / Path(local_file).name
        shutil.copy2(local_file, dest)
    elif src["url"]:
        run(["yt-dlp", "--no-playlist", "-f", "bv*[height<=1080]+ba/b[height<=1080]",
             "--merge-output-format", "mp4", "-o", str(dest_dir / "%(id)s.%(ext)s"), src["url"]])
        dest = max(dest_dir.glob("*.mp4"), key=lambda p: p.stat().st_mtime)
    else:
        raise ValueError("Give a local file or set a URL on the source.")
    info = probe(dest)
    if not info["has_audio"]:
        raise RuntimeError("Source has no audio track; cannot transcribe.")
    with db.connect() as c:
        cur = c.execute("""INSERT INTO assets (source_id, path, sha256, duration, width, height, fps, created_at)
                           VALUES (?,?,?,?,?,?,?,?)""",
                        (source_id, str(dest), sha256(dest), info["duration"], info["width"],
                         info["height"], info["fps"], db.now()))
        aid = cur.lastrowid
    db.log("asset.ingest", {"asset": aid, "source": source_id, "path": str(dest)})
    return aid
