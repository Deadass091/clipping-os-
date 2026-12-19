"""clipforge command line. Hermes (and later Discord) drive the business through these commands."""
import argparse
import json
import shutil
import subprocess
import sys

from . import db, media, moments, package, render, rights, transcribe
from .config import DB_PATH, HOME, has_secret


def cmd_status(a):
    with db.connect() as c:
        q = lambda sql: c.execute(sql).fetchall()
        src = {r[0]: r[1] for r in q("SELECT rights_status, COUNT(*) FROM sources GROUP BY 1")}
        clips = {r[0]: r[1] for r in q("SELECT status, COUNT(*) FROM clips GROUP BY 1")}
        pk = {r[0]: r[1] for r in q("SELECT status, COUNT(*) FROM packages GROUP BY 1")}
    gpu = "cuda" if transcribe._device() == "cuda" else "cpu"
    disk = shutil.disk_usage(HOME)
    secrets = {k: has_secret(k) for k in ("ANTHROPIC_API_KEY", "DISCORD_BOT_TOKEN", "YOUTUBE_CLIENT_SECRETS",
                                          "TIKTOK_CLIENT_KEY", "META_ACCESS_TOKEN", "SNAP_ACCESS_TOKEN")}
    print(json.dumps({"db": str(DB_PATH), "sources": src, "clips": clips, "packages": pk,
                      "transcribe_device": gpu, "disk_free_gb": round(disk.free / 1e9, 1),
                      "ffmpeg": bool(shutil.which("ffmpeg")), "credentials_set": secrets}, indent=2))


def cmd_creator(a):
    print(rights.add_creator(a.name, a.url, a.contact, a.niche, a.notes))


def _set_campaign(source_id, slug):
    from . import config
    config.campaign(slug)  # fails loudly if the brief file is missing
    with db.connect() as c:
        c.execute("UPDATE sources SET campaign=? WHERE id=?", (slug, source_id))
    db.log("source.campaign", {"id": source_id, "campaign": slug})


def cmd_source(a):
    if a.action == "add":
        print(rights.add_source(a.creator, a.title, a.url))
    elif a.action == "approve":
        rights.approve_source(a.id, a.rights_type, a.licence_ref, a.evidence, not a.non_commercial,
                              a.platforms, a.attribution, a.by, a.expires)
        if a.campaign:
            _set_campaign(a.id, a.campaign)
        print(f"source {a.id} approved")
    elif a.action == "campaign":
        _set_campaign(a.id, a.campaign)
        print(f"source {a.id} -> campaign {a.campaign}")
    elif a.action in ("reject", "revoke"):
        rights.set_status(a.id, "rejected" if a.action == "reject" else "revoked")
        print(f"source {a.id} {a.action}ed")
    elif a.action == "list":
        with db.connect() as c:
            for r in c.execute("""SELECT s.id, cr.name, s.title, s.rights_status, s.rights_type, s.licence_ref, s.url
                                  FROM sources s JOIN creators cr ON cr.id=s.creator_id ORDER BY s.id"""):
                print(" | ".join(str(x) for x in tuple(r)))


def cmd_ingest(a):
    print(media.ingest(a.source, a.file))


def cmd_transcribe(a):
    print(transcribe.transcribe(a.asset, a.model))


def cmd_clip(a):
    ids = moments.find(a.asset, tuple(a.bands.split(",")), a.top, not a.no_ai)
    with db.connect() as c:
        for r in c.execute(f"SELECT id, band, start, end, score, hook FROM clips WHERE id IN ({','.join('?'*len(ids))})", ids):
            print(f"#{r['id']} [{r['band']}] {r['start']:.1f}-{r['end']:.1f}s score={r['score']} :: {r['hook'][:80]}")


def cmd_edit(a):
    for t in (a.template.split(",") if a.template else [None]):
        print(render.render(a.clip, t, a.layout))


def cmd_package(a):
    print(package.build(a.clip, not a.no_ai))


def cmd_review(a):
    with db.connect() as c:
        if a.approve or a.reject:
            cid = a.approve or a.reject
            new = "approved" if a.approve else "rejected"
            c.execute("UPDATE clips SET status=? WHERE id=?", (new, cid))
            c.execute("UPDATE packages SET status=? WHERE clip_id=? AND status='draft'",
                      ("approved" if a.approve else "failed", cid))
        else:
            cid = None
            for r in c.execute("""SELECT id, band, score, status, template, hook, output_path FROM clips
                                  WHERE status IN ('candidate','rendered') ORDER BY score DESC"""):
                print(f"#{r['id']} {r['status']:9} [{r['band']}] score={r['score']} {r['template'] or ''}\n"
                      f"    hook: {r['hook'][:90]}\n    file: {r['output_path'] or '-'}")
    if cid:
        db.log(f"review.{new}", {"clip": cid}, actor=a.by)
        print(f"clip {cid} {new}")


def cmd_publish(a):
    """Stage 3. Until platform APIs are approved this only produces manual-upload packages."""
    with db.connect() as c:
        rows = c.execute("""SELECT p.id, p.platform, p.clip_id FROM packages p JOIN clips k ON k.id=p.clip_id
                            WHERE p.status='approved' AND k.status='approved'""").fetchall()
        for r in rows:
            c.execute("UPDATE packages SET status='manual_required' WHERE id=?", (r["id"],))
            print(f"clip {r['clip_id']} -> {r['platform']}: manual upload required (no approved API connection yet)")
    if not rows:
        print("Nothing approved to publish.")


def cmd_ledger(a):
    if a.action == "add":
        with db.connect() as c:
            c.execute("INSERT INTO ledger (date, kind, category, counterparty, amount, currency, note) VALUES (?,?,?,?,?,?,?)",
                      (a.date, a.kind, a.category, a.counterparty, a.amount, a.currency, a.note))
        print("recorded")
    else:
        with db.connect() as c:
            rows = c.execute("""SELECT substr(date,1,7) m, kind, category, SUM(amount) s FROM ledger
                                GROUP BY 1,2,3 ORDER BY 1,2,3""").fetchall()
            tot = c.execute("SELECT kind, SUM(amount) FROM ledger GROUP BY 1").fetchall()
        for r in rows:
            print(f"{r['m']} {r['kind']:7} {r['category']:16} {r['s']:10.2f}")
        t = {k: v for k, v in tot}
        print(f"revenue {t.get('revenue', 0):.2f} | costs {t.get('cost', 0):.2f} | "
              f"profit {t.get('revenue', 0) - t.get('cost', 0):.2f}")


def main(argv=None):
    db.init()
    p = argparse.ArgumentParser(prog="clipforge")
    sp = p.add_subparsers(dest="cmd", required=True)
    sp.add_parser("status").set_defaults(f=cmd_status)

    s = sp.add_parser("creator"); s.set_defaults(f=cmd_creator)
    s.add_argument("name"); s.add_argument("--url"); s.add_argument("--contact")
    s.add_argument("--niche", choices=list(package.NICHE_TAGS)); s.add_argument("--notes")

    s = sp.add_parser("source"); s.set_defaults(f=cmd_source)
    s.add_argument("action", choices=["add", "approve", "reject", "revoke", "list", "campaign"])
    s.add_argument("--campaign", help="slug of HOME/campaigns/<slug>.json brief (logo, hashtags, disclosure)")
    s.add_argument("--id", type=int); s.add_argument("--creator", type=int)
    s.add_argument("--title"); s.add_argument("--url")
    s.add_argument("--rights-type", choices=["own", "written_permission", "licence", "cc_by",
                                             "partner_program", "clipping_campaign"])
    s.add_argument("--licence-ref"); s.add_argument("--evidence"); s.add_argument("--attribution")
    s.add_argument("--platforms", default="youtube,tiktok,instagram,snapchat")
    s.add_argument("--non-commercial", action="store_true"); s.add_argument("--expires")
    s.add_argument("--by", default="owner")

    s = sp.add_parser("ingest"); s.set_defaults(f=cmd_ingest)
    s.add_argument("source", type=int); s.add_argument("--file")

    s = sp.add_parser("transcribe"); s.set_defaults(f=cmd_transcribe)
    s.add_argument("asset", type=int); s.add_argument("--model")

    s = sp.add_parser("clip"); s.set_defaults(f=cmd_clip)
    s.add_argument("asset", type=int); s.add_argument("--bands", default="short,medium")
    s.add_argument("--top", type=int, default=3); s.add_argument("--no-ai", action="store_true")

    s = sp.add_parser("edit"); s.set_defaults(f=cmd_edit)
    s.add_argument("clip", type=int); s.add_argument("--template", default=None, help="bold_pop, clean_minimal, boxed_highlight or channel (default: channel style when a channel is active)")
    s.add_argument("--layout", choices=["auto", "track", "blur_pad"])

    s = sp.add_parser("package"); s.set_defaults(f=cmd_package)
    s.add_argument("clip", type=int); s.add_argument("--no-ai", action="store_true")

    s = sp.add_parser("review"); s.set_defaults(f=cmd_review)
    s.add_argument("--approve", type=int); s.add_argument("--reject", type=int); s.add_argument("--by", default="owner")

    sp.add_parser("publish").set_defaults(f=cmd_publish)

    s = sp.add_parser("ledger"); s.set_defaults(f=cmd_ledger)
    s.add_argument("action", choices=["add", "report"]); s.add_argument("--date")
    s.add_argument("--kind", choices=["cost", "revenue"]); s.add_argument("--category")
    s.add_argument("--counterparty"); s.add_argument("--amount", type=float)
    s.add_argument("--currency", default="USD"); s.add_argument("--note")

    a = p.parse_args(argv)
    try:
        a.f(a)
    except rights.RightsError as e:
        print(f"BLOCKED (rights): {e}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
