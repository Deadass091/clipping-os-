"""Word-timestamped transcription with faster-whisper (GPU if available)."""
import json
import subprocess

import numpy as np

from . import db
from .config import WHISPER_DEVICE, WHISPER_MODEL, WORK


def _windows_cuda_dlls():
    """On Windows, pip's nvidia-cublas/cudnn wheels ship DLLs that must be put on the DLL search path."""
    import os
    import sys
    if sys.platform != "win32":
        return
    import site
    for base in site.getsitepackages():
        nv = os.path.join(base, "nvidia")
        if os.path.isdir(nv):
            for pkg in os.listdir(nv):
                b = os.path.join(nv, pkg, "bin")
                if os.path.isdir(b):
                    os.add_dll_directory(b)
                    os.environ["PATH"] = b + os.pathsep + os.environ.get("PATH", "")


def _resolve_model(name):
    """Use a pre-downloaded copy in ./models/faster-whisper-<name> when present (avoids slow hub downloads)."""
    from .config import ROOT
    local = ROOT / "models" / f"faster-whisper-{name}"
    return str(local) if local.is_dir() else name


def _device():
    _windows_cuda_dlls()
    if WHISPER_DEVICE != "auto":
        return WHISPER_DEVICE
    try:
        import ctranslate2
        return "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
    except Exception:
        return "cpu"


def load_audio(path, sr=16000):
    """Decode with FFmpeg directly (avoids PyAV version mismatches); mono float32 at 16 kHz."""
    raw = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(path), "-vn",
                          "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0


def transcribe(asset_id: int, model_name: str | None = None) -> str:
    from faster_whisper import WhisperModel
    with db.connect() as c:
        a = c.execute("SELECT * FROM assets WHERE id=?", (asset_id,)).fetchone()
    device = _device()
    model = WhisperModel(_resolve_model(model_name or WHISPER_MODEL), device=device,
                         compute_type="float16" if device == "cuda" else "int8")
    segments, info = model.transcribe(load_audio(a["path"]), word_timestamps=True, vad_filter=True,
                                      beam_size=5)
    out = {"language": info.language, "model": model_name or WHISPER_MODEL, "segments": []}
    for s in segments:
        out["segments"].append({
            "start": s.start, "end": s.end, "text": s.text.strip(),
            "words": [{"start": w.start, "end": w.end, "word": w.word.strip(),
                       "prob": round(w.probability, 3)} for w in (s.words or [])],
        })
    path = WORK / f"asset_{asset_id}_transcript.json"
    path.write_text(json.dumps(out, indent=1), encoding="utf-8")
    with db.connect() as c:
        c.execute("UPDATE assets SET transcript_path=? WHERE id=?", (str(path), asset_id))
    db.log("asset.transcribe", {"asset": asset_id, "device": device, "segments": len(out["segments"])})
    return str(path)


def load_words(asset_id: int) -> list[dict]:
    with db.connect() as c:
        a = c.execute("SELECT transcript_path FROM assets WHERE id=?", (asset_id,)).fetchone()
    if not a or not a["transcript_path"]:
        raise RuntimeError(f"Asset {asset_id} has no transcript yet.")
    data = json.loads(open(a["transcript_path"], encoding="utf-8").read())
    return [w for s in data["segments"] for w in s["words"] if w["word"]]
