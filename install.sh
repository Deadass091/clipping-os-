#!/usr/bin/env bash
# Install clipforge on Ubuntu 24.04 (Abacus VM) or WSL/Linux on the RTX 4060 PC.
# Inspects first; installs only what is missing. No secrets are read or printed.
set -euo pipefail
cd "$(dirname "$0")"
need() { command -v "$1" >/dev/null 2>&1; }
echo "== inspect"
for t in python3 ffmpeg ffprobe git; do need $t && echo "ok  $t" || echo "MISSING $t"; done
need nvidia-smi && nvidia-smi --query-gpu=name,memory.total --format=csv,noheader || echo "no NVIDIA GPU visible (CPU transcription)"
MISSING=()
need ffmpeg || MISSING+=(ffmpeg)
python3 -c "import venv" 2>/dev/null || MISSING+=(python3-venv)
fc-list | grep -i "Inter" >/dev/null || MISSING+=(fonts-inter)
if [ ${#MISSING[@]} -gt 0 ]; then
  echo "== installing: ${MISSING[*]}"; sudo apt-get update -q && sudo apt-get install -y -q "${MISSING[@]}"
fi
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt
[ -f .env ] || { cp .env.example .env; chmod 600 .env; echo "created .env (fill in keys later)"; }
.venv/bin/python -m clipforge.cli status
echo "== done. Try: .venv/bin/python -m clipforge.cli --help"
