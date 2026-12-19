# Install clipforge natively on Windows (RTX GPU optional). Inspects first; installs only what is missing.
# Usage (PowerShell, in this folder):  powershell -ExecutionPolicy Bypass -File .\install.ps1 [-InstallHermesSkill]
param([switch]$InstallHermesSkill)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
function Have($c) { [bool](Get-Command $c -ErrorAction SilentlyContinue) }

Write-Host "== inspect"
foreach ($t in "py","python","ffmpeg","ffprobe","git") { if (Have $t) { Write-Host "ok  $t" } else { Write-Host "MISSING $t" } }
$gpu = Have "nvidia-smi"
if ($gpu) { nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader } else { Write-Host "no NVIDIA GPU visible (CPU transcription)" }
if (-not (Have "ffmpeg")) { throw "FFmpeg is required: winget install Gyan.FFmpeg" }

if (-not (Test-Path ".venv")) {
  if (Have "py") { py -3 -m venv .venv } else { python -m venv .venv }
}
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -q --upgrade pip
& $py -m pip install -q -r requirements.txt
if ($gpu) {
  Write-Host "== installing CUDA runtime libraries for faster-whisper (cuBLAS + cuDNN 9)"
  & $py -m pip install -q "nvidia-cublas-cu12" "nvidia-cudnn-cu12>=9,<10"
}
if (-not (Test-Path ".env")) {
  Copy-Item .env.example .env
  if ($gpu) { (Get-Content .env) -replace '^WHISPER_DEVICE=auto.*','WHISPER_DEVICE=cuda' -replace '^WHISPER_MODEL=small.en.*','WHISPER_MODEL=large-v3' | Set-Content .env }
  Write-Host "created .env (fill in keys later; never share it)"
}
if ($InstallHermesSkill) {
  $hh = Join-Path $env:LOCALAPPDATA "hermes\skills\clipforge"
  New-Item -ItemType Directory -Force $hh | Out-Null
  Copy-Item hermes\skills\clipforge\SKILL.md $hh -Force
  Write-Host "Hermes skill installed at $hh"
}
& $py -m clipforge.cli status
Write-Host "== done. Run:  .\.venv\Scripts\python.exe -m clipforge.cli --help"
