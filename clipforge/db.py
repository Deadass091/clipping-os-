"""SQLite store: creators, rights-checked sources, clips, publish packages, analytics, money."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS creators (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  channel_url TEXT,
  contact TEXT,
  niche TEXT,
  notes TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sources (
  id INTEGER PRIMARY KEY,
  creator_id INTEGER NOT NULL REFERENCES creators(id),
  title TEXT,
  url TEXT,
  rights_status TEXT NOT NULL DEFAULT 'pending'
     CHECK (rights_status IN ('pending','approved','rejected','revoked')),
  rights_type TEXT CHECK (rights_type IN
     ('own','written_permission','licence','cc_by','partner_program','clipping_campaign')),
  licence_ref TEXT,            -- e.g. contract id, email subject+date, CC licence URL, campaign URL
  evidence_path TEXT,          -- file under data/evidence
  commercial_allowed INTEGER NOT NULL DEFAULT 0,
  platforms_allowed TEXT NOT NULL DEFAULT 'youtube,tiktok,instagram,snapchat',
  attribution TEXT,            -- credit line that must appear on every post
  approved_by TEXT,
  approved_at TEXT,
  expires_at TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS assets (
  id INTEGER PRIMARY KEY,
  source_id INTEGER NOT NULL REFERENCES sources(id),
  path TEXT NOT NULL,
  sha256 TEXT,
  duration REAL, width INTEGER, height INTEGER, fps REAL,
  transcript_path TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS clips (
  id INTEGER PRIMARY KEY,
  asset_id INTEGER NOT NULL REFERENCES assets(id),
  start REAL NOT NULL, end REAL NOT NULL,
  band TEXT,                   -- short / medium / long
  score REAL,
  hook TEXT,                   -- verbatim opening line
  headline TEXT,               -- on-screen/packaging title (never presented as a quote)
  reason TEXT,
  transcript TEXT,             -- verbatim text of the clip
  status TEXT NOT NULL DEFAULT 'candidate'
     CHECK (status IN ('candidate','rendered','approved','rejected','published')),
  template TEXT,
  output_path TEXT,
  cover_path TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS packages (
  id INTEGER PRIMARY KEY,
  clip_id INTEGER NOT NULL REFERENCES clips(id),
  platform TEXT NOT NULL CHECK (platform IN ('youtube','tiktok','instagram','snapchat')),
  title TEXT, caption TEXT, description TEXT, hashtags TEXT, cta TEXT,
  status TEXT NOT NULL DEFAULT 'draft'
     CHECK (status IN ('draft','approved','scheduled','published','manual_required','failed')),
  scheduled_at TEXT, published_url TEXT, published_at TEXT, error TEXT,
  UNIQUE (clip_id, platform)
);
CREATE TABLE IF NOT EXISTS analytics (
  id INTEGER PRIMARY KEY,
  package_id INTEGER NOT NULL REFERENCES packages(id),
  captured_at TEXT NOT NULL,
  views INTEGER, watch_time_s REAL, avg_pct_viewed REAL,
  likes INTEGER, comments INTEGER, shares INTEGER, saves INTEGER,
  followers_gained INTEGER, ctr REAL, revenue REAL,
  raw_json TEXT
);
CREATE TABLE IF NOT EXISTS ledger (
  id INTEGER PRIMARY KEY,
  date TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('cost','revenue')),
  category TEXT NOT NULL,      -- ai_subscription, api_usage, hosting, storage, processing, editing, partnership, service, sponsorship, affiliate, platform
  counterparty TEXT,
  amount REAL NOT NULL,
  currency TEXT NOT NULL DEFAULT 'USD',
  note TEXT
);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY,
  ts TEXT NOT NULL, actor TEXT, action TEXT NOT NULL, detail TEXT
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init():
    with connect() as c:
        c.executescript(SCHEMA)
        cols = {r[1] for r in c.execute("PRAGMA table_info(sources)")}
        if "campaign" not in cols:
            c.execute("ALTER TABLE sources ADD COLUMN campaign TEXT")


def log(action: str, detail=None, actor: str = "clipforge"):
    with connect() as c:
        c.execute("INSERT INTO audit_log (ts, actor, action, detail) VALUES (?,?,?,?)",
                  (now(), actor, action, json.dumps(detail) if detail is not None else None))
