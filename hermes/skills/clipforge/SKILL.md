---
name: clipforge
description: Run the clipping business pipeline (status, discover/rights, clip, edit, review, publish packages, analytics, ledger) through the clipforge CLI. Use for any /status /discover /clip /edit /review /publish /analytics /report request from Discord.
---

# clipforge operator skill

The pipeline lives in the clipping-os folder. Always run commands from there with its venv:

    Windows:  cd %USERPROFILE%\Documents\clipping-os && .venv\Scripts\python.exe -m clipforge.cli <command>
    Linux:    cd ~/clipping-os && .venv/bin/python -m clipforge.cli <command>

## Hard rules
- Never ingest, edit or package a source that is not `approved` in the rights database. The CLI enforces this; if it prints `BLOCKED (rights)`, report it to the owner and stop.
- Never approve a source yourself. Only the owner approves rights (`source approve`) and clips (`review --approve`).
- Never publish publicly. `publish` only marks approved packages for manual upload until the owner explicitly enables autonomous publishing.
- Never print or post the contents of `.env` or any token.

## Discord command mapping
| Discord | CLI |
|---|---|
| /status | `status` |
| /discover | `source list` (new sources are added by the owner with `creator` + `source add`) |
| /clip <asset> | `clip <asset_id> --bands short,medium --top 3` |
| /edit <clip> [template] | `edit <clip_id> --template bold_pop` (templates: bold_pop, clean_minimal, boxed_highlight) |
| /review | `review` — post each clip's hook, score and file; attach the cover image |
| /review approve <clip> | only when the owner typed it: `review --approve <clip_id> --by <discord user>` |
| /publish | `package <clip_id>` then `publish`; post the UPLOAD.md text for manual upload |
| /analytics, /report | `ledger report` (platform analytics import arrives in stage 4) |

Full pipeline for a newly approved source:
`ingest <source_id> [--file path]` → `transcribe <asset_id>` → `clip <asset_id>` → `edit <clip_id>` → `package <clip_id>` → owner reviews.
