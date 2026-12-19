import json
import os
from functools import lru_cache
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

ROOT = Path(__file__).resolve().parent.parent
HOME = Path(os.environ.get("CLIPFORGE_HOME") or (ROOT / "data")).resolve()
DB_PATH = HOME / "clipforge.db"
MEDIA = HOME / "media"          # ingested source files
WORK = HOME / "work"            # transcripts, temp
OUT = HOME / "out"              # rendered clips + packages
EVIDENCE = HOME / "evidence"    # licences / permission emails
TEMPLATES = ROOT / "templates"

WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small.en")
WHISPER_DEVICE = os.environ.get("WHISPER_DEVICE", "auto")
LLM_MODEL = os.environ.get("CLIPFORGE_LLM_MODEL", "claude-opus-5-5")
BRAND_HANDLE = os.environ.get("BRAND_HANDLE", "@yourbrand")

for d in (HOME, MEDIA, WORK, OUT, EVIDENCE):
    d.mkdir(parents=True, exist_ok=True)


CHANNEL_ID = os.environ.get("CLIPFORGE_CHANNEL", "").strip()
CHANNELS_DIR = ROOT / "channels"


@lru_cache(maxsize=1)
def channel() -> dict:
    """The active channel's config (channels/<id>/channel.json), or {} when running without a channel."""
    if not CHANNEL_ID:
        return {}
    p = CHANNELS_DIR / CHANNEL_ID / "channel.json"
    if not p.exists():
        raise SystemExit(f"Unknown channel '{CHANNEL_ID}' (no {p})")
    return json.loads(p.read_text(encoding="utf-8"))


if channel().get("handle") and "BRAND_HANDLE" not in os.environ:
    BRAND_HANDLE = channel()["handle"]


CAMPAIGNS = HOME / "campaigns"


def campaign(slug: str | None) -> dict | None:
    """Clipping-campaign brief saved as HOME/campaigns/<slug>.json (logo, hashtags, disclosure, rules)."""
    if not slug:
        return None
    p = CAMPAIGNS / f"{slug}.json"
    if not p.exists():
        raise FileNotFoundError(f"campaign brief not found: {p}")
    d = json.loads(p.read_text(encoding="utf-8"))
    if d.get("logo"):
        lp = Path(d["logo"])
        d["logo"] = str(lp if lp.is_absolute() else (CAMPAIGNS / lp).resolve())
    d["slug"] = slug
    return d


def has_secret(name: str) -> bool:
    """Report whether a secret is set without ever returning its value."""
    return bool(os.environ.get(name, "").strip())
