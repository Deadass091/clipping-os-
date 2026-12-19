"""clipnet: run the clipping engine for four separate channels.

Each channel has its own config (channels/<id>/), its own data folder and database
(<DATA_ROOT>/<id>/), and its own brand handle. Every command is logged in network.db.

    python -m network.clipnet init
    python -m network.clipnet channels
    python -m network.clipnet status
    python -m network.clipnet run gta6 source list          # any clipforge command, for one channel
    python -m network.clipnet smoke [channel ...]          # end-to-end test per channel
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHANNELS_DIR = ROOT / "channels"
SUBDIRS = ("evidence", "inbox", "media", "work", "out", "published")


def data_root() -> Path:
    if os.environ.get("CLIPNET_DATA"):
        return Path(os.environ["CLIPNET_DATA"]).resolve()
    if sys.platform == "win32" and Path("D:/").exists():
        return Path("D:/clipnet-data")
    return ROOT / "clipnet-data"


def channels() -> dict:
    out = {}
    for d in sorted(CHANNELS_DIR.iterdir()):
        f = d / "channel.json"
        if f.exists():
            out[d.name] = json.loads(f.read_text(encoding="utf-8"))
    return out


def network_db():
    root = data_root()
    root.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(root / "network.db")
    c.execute("""CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, ts TEXT, channel TEXT,
                 command TEXT, exit_code INTEGER, seconds REAL)""")
    return c


def channel_env(ch_id: str) -> dict:
    cfg = channels()[ch_id]
    home = data_root() / ch_id
    env = dict(os.environ, CLIPFORGE_HOME=str(home), CLIPFORGE_CHANNEL=ch_id, BRAND_HANDLE=cfg["handle"])
    return env


def run(ch_id: str, args: list[str], capture=False):
    if ch_id not in channels():
        raise SystemExit(f"Unknown channel '{ch_id}'. Known: {', '.join(channels())}")
    t = time.time()
    p = subprocess.run([sys.executable, "-m", "clipforge.cli", *args], cwd=ROOT, env=channel_env(ch_id),
                       capture_output=capture, text=True)
    with network_db() as c:
        c.execute("INSERT INTO runs (ts, channel, command, exit_code, seconds) VALUES (?,?,?,?,?)",
                  (datetime.now(timezone.utc).isoformat(timespec="seconds"), ch_id, " ".join(args),
                   p.returncode, round(time.time() - t, 2)))
    return p


def cmd_init(_):
    for ch_id, cfg in channels().items():
        home = data_root() / ch_id
        for s in SUBDIRS:
            (home / s).mkdir(parents=True, exist_ok=True)
        run(ch_id, ["status"], capture=True)   # creates channel.db
        print(f"{ch_id:7} {cfg['name']:18} {cfg['handle']:18} -> {home}")
    network_db().close()
    print(f"network.db -> {data_root() / 'network.db'}")


def cmd_channels(_):
    for ch_id, cfg in channels().items():
        print(f"{ch_id:7} {cfg['name']:18} {cfg['handle']:18} monetised={cfg['monetised']!s:5} "
              f"bands={','.join(cfg['bands'])}  {cfg['topic']}")


def summary(ch_id: str) -> dict:
    db = data_root() / ch_id / "clipforge.db"
    out = {"sources": {}, "clips": {}, "packages": {}}
    if not db.exists():
        return out
    c = sqlite3.connect(db)
    for table, col in (("sources", "rights_status"), ("clips", "status"), ("packages", "status")):
        out[table] = dict(c.execute(f"SELECT {col}, COUNT(*) FROM {table} GROUP BY 1").fetchall())
    led = dict(c.execute("SELECT kind, COALESCE(SUM(amount),0) FROM ledger GROUP BY 1").fetchall())
    out["revenue"], out["costs"] = led.get("revenue", 0), led.get("cost", 0)
    views = c.execute("SELECT COALESCE(SUM(views),0) FROM analytics").fetchone()[0]
    out["views"] = views
    c.close()
    return out


def cmd_status(_):
    print(f"data root: {data_root()}  (free {shutil.disk_usage(data_root().anchor or '/').free / 1e9:.0f} GB)")
    for ch_id, cfg in channels().items():
        s = summary(ch_id)
        print(f"\n[{ch_id}] {cfg['name']} {cfg['handle']}")
        print(f"  sources {s['sources']}  clips {s['clips']}  packages {s['packages']}")
        print(f"  views {s.get('views', 0)}  revenue {s.get('revenue', 0):.2f}  costs {s.get('costs', 0):.2f}")


def cmd_run(a):
    sys.exit(run(a[0], a[1:]).returncode)


def cmd_smoke(a):
    """Full pipeline per channel on the bundled self-made sample, in a throwaway data root."""
    targets = a or list(channels())
    os.environ["CLIPNET_DATA"] = str(ROOT / "data_smoke_network")
    shutil.rmtree(os.environ["CLIPNET_DATA"], ignore_errors=True)
    model = os.environ.get("SMOKE_MODEL", "small.en")
    sample = str(ROOT / "tests" / "sample_podcast_60s.mp4")
    failed = False
    for ch_id in targets:
        band = channels()[ch_id]["bands"][-1]
        steps = [["creator", "Smoke Test Show"], ["source", "add", "--creator", "1", "--title", "Sample episode"],
                 ["source", "approve", "--id", "1", "--rights-type", "own", "--licence-ref", "self-made test asset",
                  "--attribution", "Smoke Test Show"],
                 ["ingest", "1", "--file", sample], ["transcribe", "1", "--model", model],
                 ["clip", "1", "--bands", band, "--top", "1", "--no-ai"], ["edit", "1"],
                 ["package", "1", "--no-ai"]]
        for st in steps:
            p = run(ch_id, st, capture=True)
            ok = p.returncode == 0
            print(f"[{'PASS' if ok else 'FAIL'}] {ch_id}: {' '.join(st[:2])}")
            if not ok:
                print(p.stdout[-1500:], p.stderr[-2500:])
                failed = True
                break
    cmd_status([])
    sys.exit(1 if failed else 0)


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("init", "channels", "status", "run", "smoke"):
        print(__doc__)
        sys.exit(1)
    {"init": cmd_init, "channels": cmd_channels, "status": cmd_status, "run": cmd_run,
     "smoke": cmd_smoke}[sys.argv[1]](sys.argv[2:])


if __name__ == "__main__":
    main()
