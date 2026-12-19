# clipping-os (clipforge)

Rights-first pipeline for a short-form clipping business: approved source → transcript → best moments →
vertical 9:16 edit with animated captions → per-platform upload package → human approval → publish.

## Status (stage 1, tested 2026-12-19)
| Part | State |
|---|---|
| Rights database + gate (creators, sources, licence evidence, expiry, per-platform clearance) | working, tested |
| Ingest (local file or URL via yt-dlp, rights-gated) | working (local file tested; URL path needs network on host) |
| Transcription (faster-whisper, word timestamps, CUDA when present) | working, tested (small.en) |
| Moment finder (heuristic scorer; optional Claude ranker picks sentence ranges only) | heuristic tested; Claude ranker needs `ANTHROPIC_API_KEY` |
| Renderer: pause removal, speaker reframing, blurred-background fallback, loudness, 3 caption templates, cover | working, tested |
| Upload packages (YouTube/TikTok/Instagram/Snapchat copy, hashtags, CTA, credit line) | working, tested (template copy) |
| Review/approval gate + publish queue (manual upload until APIs approved) | working, tested |
| Ledger (costs, revenue, profit) | working, tested |
| Hermes skill / Discord commands | written, not yet tested (needs your Hermes host) |
| Platform API publishing, analytics import | stage 3–4 |

## Install
    ./install.sh                 # Ubuntu 24.04 / WSL; installs only what is missing
    .venv/bin/python -m clipforge.cli status

## Daily flow
    clipforge creator "Show Name" --url https://... --niche business
    clipforge source add --creator 1 --title "Episode 12" --url https://...
    clipforge source approve --id 1 --rights-type written_permission \
        --licence-ref "Email from <creator> 2026-12-18: clipping + monetisation OK" \
        --evidence data/evidence/show-permission.pdf --attribution "Show Name"
    clipforge ingest 1                 # refuses unless approved
    clipforge transcribe 1
    clipforge clip 1 --bands short,medium,long --top 3
    clipforge edit 4 --template bold_pop      # or clean_minimal, boxed_highlight
    clipforge package 4
    clipforge review                   # list
    clipforge review --approve 4       # owner only
    clipforge publish                  # marks approved packages for manual upload (stage 1)

(`clipforge` = `.venv/bin/python -m clipforge.cli`)

## Rules baked into the code
- No ingest/render/package without an approved source that has proof (licence ref or evidence file) and an attribution line.
- Clips are cut only on real sentence boundaries; captions are the transcript verbatim. The AI ranker returns sentence indices, never text.
- Every package carries the creator credit. Nothing is published without `review --approve`.
- Secrets live in `.env` (chmod 600). `status` reports only whether a key is set, never its value.

See `docs/ARCHITECTURE.md` for the full design.
