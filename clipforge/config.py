import os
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


def has_secret(name: str) -> bool:
    """Report whether a secret is set without ever returning its value."""
    return bool(os.environ.get(name, "").strip())
