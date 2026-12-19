"""End-to-end smoke test on the bundled self-made sample. Usage: python tests/smoke_test.py [--model small.en]"""
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOME = ROOT / "data_smoke"
model = sys.argv[sys.argv.index("--model") + 1] if "--model" in sys.argv else "small.en"
shutil.rmtree(HOME, ignore_errors=True)
env = dict(os.environ, CLIPFORGE_HOME=str(HOME), BRAND_HANDLE="@smoketest")


def cf(*args, expect=0):
    t = time.time()
    p = subprocess.run([sys.executable, "-m", "clipforge.cli", *args], cwd=ROOT, env=env,
                       capture_output=True, text=True)
    ok = p.returncode == expect
    print(f"[{'PASS' if ok else 'FAIL'}] clipforge {' '.join(args)}  ({time.time() - t:.1f}s)")
    if not ok:
        print(p.stdout[-2000:], p.stderr[-3000:])
        sys.exit(1)
    return p.stdout.strip()


cf("creator", "Smoke Test Show", "--niche", "business")
cf("source", "add", "--creator", "1", "--title", "Sample")
cf("ingest", "1", "--file", str(ROOT / "tests" / "sample_podcast_60s.mp4"), expect=2)   # must be blocked
cf("source", "approve", "--id", "1", "--rights-type", "own", "--licence-ref", "self-made test asset",
   "--attribution", "Smoke Test Show")
cf("ingest", "1", "--file", str(ROOT / "tests" / "sample_podcast_60s.mp4"))
cf("transcribe", "1", "--model", model)
print(cf("clip", "1", "--bands", "short", "--top", "1", "--no-ai"))
for t in ("bold_pop", "clean_minimal", "boxed_highlight"):
    cf("edit", "1", "--template", t)
cf("package", "1", "--no-ai")
cf("review", "--approve", "1")
print(cf("publish"))
print(cf("status"))
print(f"\nAll steps passed. Outputs: {HOME / 'out' / 'clip_1'}")

# ---- campaign brief: logo overlay + disclosure + required hashtags ----
import json as _json
camp_dir = HOME / "campaigns"; camp_dir.mkdir(parents=True, exist_ok=True)
subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=0x00FF00:s=300x120",
                "-frames:v", "1", str(camp_dir / "logo.png")], check=True)
(camp_dir / "test_campaign.json").write_text(_json.dumps({
    "name": "Test Campaign", "logo": "logo.png", "logo_position": "br", "logo_width": 220,
    "hashtags": ["#testpartner", "#clipping"], "disclosure": "#ad",
    "rules": ["Logo on screen for the whole clip"], "submit_within_minutes": 30}), encoding="utf-8")
cf("source", "campaign", "--id", "1", "--campaign", "test_campaign")
out = cf("edit", "1", "--template", "bold_pop")
cf("package", "1", "--no-ai")
man = _json.loads((HOME / "out" / "clip_1" / "package" / "manifest.json").read_text(encoding="utf-8"))
tt = man["platforms"]["tiktok"]
assert tt["caption"].startswith("#ad"), tt["caption"]
assert tt["hashtags"][:2] == ["#testpartner", "#clipping"], tt["hashtags"]
assert man["campaign"]["slug"] == "test_campaign"
# logo pixel: bottom-right box centre should be bright green
px = subprocess.run(["ffmpeg", "-loglevel", "error", "-ss", "2", "-i", out, "-frames:v", "1",
                     "-vf", "crop=10:10:1080-40-110-5:1920-360-44-5", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                    capture_output=True, check=True).stdout
r, g, b = px[0], px[1], px[2]
assert g > 200 and r < 80 and b < 80, (r, g, b)
print("[PASS] campaign logo overlay, disclosure and hashtags")
