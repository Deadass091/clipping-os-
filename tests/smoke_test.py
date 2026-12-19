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
