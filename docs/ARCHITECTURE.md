# Architecture

```
 Discord (control room)                       You: approve sources, approve clips
     |  /status /clip /edit /review /publish /report
     v
 Hermes Agent (Abacus VM, always on) --skill--> clipforge CLI
                                                  |
   +----------------+-------------+---------------+---------------+-------------+
   | Rights DB      | Ingest      | Transcribe    | Moments       | Render      |
   | creators,      | file / URL  | faster-whisper| heuristic +   | FFmpeg:     |
   | sources,       | (approved   | word stamps   | optional      | pause cut,  |
   | licences,      |  only)      | (CUDA on PC)  | Claude ranker | reframe,    |
   | expiry         |             |               | (indices only)| captions,   |
   +----------------+-------------+---------------+---------------+ loudnorm,   |
                                                                  | cover       |
                                                                  +------+------+
                                                                         v
   Packages (per-platform copy + credit) -> Review gate (owner) -> Publish queue
                                                                   |  manual upload pack today
                                                                   |  API adapters when approved:
                                                                   |  YouTube Data API, TikTok Content
                                                                   |  Posting API, Instagram Graph API,
                                                                   |  Snap Public Profile API
                                                                   v
                                   Analytics collectors -> SQLite -> weekly report
                                   Ledger (costs / revenue / profit)
```

Data: SQLite at `$CLIPFORGE_HOME/clipforge.db` (tables: creators, sources, assets, clips, packages,
analytics, ledger, audit_log). Media under `$CLIPFORGE_HOME/media`, outputs under `$CLIPFORGE_HOME/out/clip_<id>/`.

Compute split: the Abacus VM runs Hermes, the database, scheduling and light jobs. The RTX 4060 PC can
run transcription (large-v3 on CUDA) and NVENC rendering as a worker when volume grows.

Safety: rights gate on every stage; human approval before publish; secrets only in `.env`; every
action written to `audit_log`.
