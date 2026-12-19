"""Local dashboard for the four-channel network. Standard library only; binds to 127.0.0.1.

    python -m network.dashboard            # then open http://localhost:8787
"""
import html
import json
import mimetypes
import os
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .clipnet import channels, data_root, network_db, run

PORT = int(os.environ.get("CLIPNET_PORT", "8787"))
e = html.escape

CSS = """
*{box-sizing:border-box}body{margin:0;font:15px/1.45 Inter,Segoe UI,system-ui,sans-serif;background:#0f1218;color:#e8eaf0}
a{color:#8fb4ff;text-decoration:none}header{display:flex;gap:18px;align-items:center;padding:14px 24px;background:#161b24;border-bottom:1px solid #252c3a}
header b{font-size:17px;margin-right:12px}main{padding:22px 24px;max-width:1300px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:16px}
.card{background:#161b24;border:1px solid #252c3a;border-radius:10px;padding:16px}
.card h3{margin:0 0 4px}.muted{color:#8a93a6;font-size:13px}.stat{display:flex;justify-content:space-between;padding:3px 0}
.pill{display:inline-block;padding:1px 8px;border-radius:99px;font-size:12px;background:#252c3a;margin-right:4px}
.ok{background:#1f4d33}.warn{background:#5a4417}.bad{background:#5a1f24}
table{width:100%;border-collapse:collapse;background:#161b24;border-radius:10px;overflow:hidden}
th,td{padding:8px 10px;border-bottom:1px solid #252c3a;text-align:left;vertical-align:top;font-size:14px}th{color:#8a93a6;font-weight:600}
.clip{display:grid;grid-template-columns:270px 1fr;gap:18px;margin-bottom:18px}
video{width:270px;border-radius:8px;background:#000}button{font:inherit;border:0;border-radius:8px;padding:8px 18px;cursor:pointer;color:#fff}
.approve{background:#2f8f55}.reject{background:#8f2f3a;margin-left:8px}.tabs a{margin-right:14px}
pre{white-space:pre-wrap;background:#0f1218;padding:8px;border-radius:6px;font-size:13px;margin:4px 0}
"""


def db(ch):
    p = data_root() / ch / "clipforge.db"
    if not p.exists():
        return None
    c = sqlite3.connect(p)
    c.row_factory = sqlite3.Row
    return c


def counts(c, table, col):
    return dict(c.execute(f"SELECT {col}, COUNT(*) FROM {table} GROUP BY 1").fetchall()) if c else {}


def page(title, body):
    nav = "".join(f'<a href="/review?ch={k}">{e(v["name"])}</a>' for k, v in channels().items())
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>{e(title)} - clipnet</title>
<style>{CSS}</style></head><body><header><b>clipnet</b><a href="/">Overview</a><a href="/review">Review queue</a>
<a href="/sources">Sources &amp; rights</a><a href="/money">Money</a><span class="muted">|</span>{nav}</header>
<main>{body}</main></body></html>"""


def overview():
    cards = []
    for ch, cfg in channels().items():
        c = db(ch)
        clips, pk, src = counts(c, "clips", "status"), counts(c, "packages", "status"), counts(c, "sources", "rights_status")
        views = c.execute("SELECT COALESCE(SUM(views),0) FROM analytics").fetchone()[0] if c else 0
        led = dict(c.execute("SELECT kind, COALESCE(SUM(amount),0) FROM ledger GROUP BY 1").fetchall()) if c else {}
        mon = '<span class="pill ok">monetised</span>' if cfg["monetised"] else '<span class="pill warn">not monetised</span>'
        cards.append(f"""<div class="card"><h3>{e(cfg['name'])}</h3><div class="muted">{e(cfg['handle'])} · {e(cfg['topic'])}</div>
<p>{mon}</p>
<div class="stat"><span>Approved sources</span><b>{src.get('approved', 0)}</b></div>
<div class="stat"><span>Waiting for permission</span><b>{src.get('pending', 0)}</b></div>
<div class="stat"><span>Clips to review</span><b><a href="/review?ch={ch}">{clips.get('rendered', 0)}</a></b></div>
<div class="stat"><span>Approved clips</span><b>{clips.get('approved', 0)}</b></div>
<div class="stat"><span>Ready for manual upload</span><b>{pk.get('manual_required', 0)}</b></div>
<div class="stat"><span>Published</span><b>{pk.get('published', 0)}</b></div>
<div class="stat"><span>Views</span><b>{views:,}</b></div>
<div class="stat"><span>Revenue / costs</span><b>${led.get('revenue', 0):.2f} / ${led.get('cost', 0):.2f}</b></div></div>""")
        if c:
            c.close()
    with network_db() as n:
        runs = n.execute("SELECT ts, channel, command, exit_code, seconds FROM runs ORDER BY id DESC LIMIT 12").fetchall()
    rows = "".join(f"<tr><td>{e(r[0][:19])}</td><td>{e(r[1])}</td><td>{e(r[2])}</td>"
                   f"<td>{'ok' if r[3] == 0 else 'exit ' + str(r[3])}</td><td>{r[4]}s</td></tr>" for r in runs)
    return page("Overview", f"""<h2>All channels</h2><div class="grid">{''.join(cards)}</div>
<h2>Recent activity</h2><table><tr><th>Time (UTC)</th><th>Channel</th><th>Command</th><th>Result</th><th>Took</th></tr>{rows}</table>""")


def review(sel):
    out = ["<h2>Review queue</h2><p class='muted'>Nothing is published without your approval. "
           "Approving marks the clip and its platform packages ready to post.</p>"]
    for ch, cfg in channels().items():
        if sel and ch != sel:
            continue
        c = db(ch)
        if not c:
            continue
        clips = c.execute("""SELECT k.*, s.title AS src_title, s.url AS src_url, s.rights_type, s.licence_ref,
                             cr.name AS creator FROM clips k JOIN assets a ON a.id=k.asset_id
                             JOIN sources s ON s.id=a.source_id JOIN creators cr ON cr.id=s.creator_id
                             WHERE k.status='rendered' ORDER BY k.score DESC""").fetchall()
        out.append(f"<h3>{e(cfg['name'])} <span class='muted'>{len(clips)} waiting</span></h3>")
        if not clips:
            out.append("<p class='muted'>Nothing waiting.</p>")
        for k in clips:
            pk = c.execute("SELECT platform, title, caption, description, hashtags, cta FROM packages WHERE clip_id=?",
                           (k["id"],)).fetchall()
            copy = "".join(f"<div><span class='pill'>{e(p['platform'])}</span>"
                           f"<pre>{e(p['title'] or p['caption'] or '')}\n{e(p['hashtags'] or '')}</pre></div>" for p in pk)
            if not pk:
                copy = "<p class='muted'>No upload package yet.</p>"
            out.append(f"""<div class="clip card"><video controls preload="metadata" poster="/media?ch={ch}&clip={k['id']}&kind=cover"
src="/media?ch={ch}&clip={k['id']}&kind=video"></video><div>
<div><b>{e(k['hook'][:140])}</b></div>
<div class="muted">Clip #{k['id']} · {k['band']} · {k['end'] - k['start']:.0f}s · score {k['score']} · {e(k['reason'] or '')}</div>
<p><span class="pill">{e(k['creator'])}</span><span class="pill ok">{e(k['rights_type'] or '')}</span>
<span class="muted">{e(k['licence_ref'] or '')}</span></p>
<details><summary>Transcript</summary><pre>{e(k['transcript'] or '')}</pre></details>
{copy}
<form method="post" action="/decide" style="margin-top:10px"><input type="hidden" name="ch" value="{ch}">
<input type="hidden" name="clip" value="{k['id']}"><button class="approve" name="action" value="approve">Approve</button>
<button class="reject" name="action" value="reject">Reject</button></form></div></div>""")
        c.close()
    return page("Review", "".join(out))


def sources():
    out = ["<h2>Sources &amp; rights</h2>"]
    for ch, cfg in channels().items():
        c = db(ch)
        if not c:
            continue
        rows = c.execute("""SELECT s.id, cr.name, s.title, s.rights_status, s.rights_type, s.licence_ref, s.expires_at,
                            s.platforms_allowed FROM sources s JOIN creators cr ON cr.id=s.creator_id ORDER BY s.id DESC""").fetchall()
        cls = {"approved": "ok", "pending": "warn"}
        body = "".join(f"<tr><td>{r[0]}</td><td>{e(r[1])}</td><td>{e(r[2] or '')}</td>"
                       f"<td><span class='pill {cls.get(r[3], 'bad')}'>{e(r[3])}</span></td><td>{e(r[4] or '')}</td>"
                       f"<td>{e(r[5] or '')}</td><td>{e(r[6] or '-')}</td><td>{e(r[7])}</td></tr>" for r in rows)
        out.append(f"<h3>{e(cfg['name'])}</h3><table><tr><th>#</th><th>Creator</th><th>Source</th><th>Status</th>"
                   f"<th>Type</th><th>Proof</th><th>Expires</th><th>Platforms</th></tr>{body or '<tr><td colspan=8 class=muted>No sources yet</td></tr>'}</table>")
        c.close()
    return page("Sources", "".join(out))


def money():
    rows, tot_r, tot_c = [], 0.0, 0.0
    for ch, cfg in channels().items():
        c = db(ch)
        led = dict(c.execute("SELECT kind, COALESCE(SUM(amount),0) FROM ledger GROUP BY 1").fetchall()) if c else {}
        r, k = led.get("revenue", 0), led.get("cost", 0)
        tot_r, tot_c = tot_r + r, tot_c + k
        rows.append(f"<tr><td>{e(cfg['name'])}</td><td>${r:.2f}</td><td>${k:.2f}</td><td>${r - k:.2f}</td></tr>")
        if c:
            c.close()
    rows.append(f"<tr><th>Total</th><th>${tot_r:.2f}</th><th>${tot_c:.2f}</th><th>${tot_r - tot_c:.2f}</th></tr>")
    return page("Money", "<h2>Money</h2><p class='muted'>From each channel's ledger (python -m network.clipnet run "
                "&lt;channel&gt; ledger add ...). Real numbers only.</p><table><tr><th>Channel</th><th>Revenue</th>"
                f"<th>Costs</th><th>Profit</th></tr>{''.join(rows)}</table>")


class Handler(BaseHTTPRequestHandler):
    def send(self, body, code=200, ctype="text/html; charset=utf-8"):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path == "/":
                return self.send(overview())
            if u.path == "/review":
                return self.send(review(q.get("ch")))
            if u.path == "/sources":
                return self.send(sources())
            if u.path == "/money":
                return self.send(money())
            if u.path == "/media":
                return self.media(q)
            self.send("Not found", 404, "text/plain")
        except Exception as ex:     # show the error locally instead of a blank page
            self.send(page("Error", f"<pre>{e(repr(ex))}</pre>"), 500)

    def media(self, q):
        ch, clip = q.get("ch"), q.get("clip", "")
        if ch not in channels() or not clip.isdigit():
            return self.send("Bad request", 400, "text/plain")
        c = db(ch)
        row = c.execute("SELECT output_path, cover_path FROM clips WHERE id=?", (int(clip),)).fetchone()
        c.close()
        if not row:
            return self.send("Not found", 404, "text/plain")
        path = Path(row[0] if q.get("kind") == "video" else row[1]).resolve()
        if not path.is_file() or data_root().resolve() not in path.parents:
            return self.send("Not found", 404, "text/plain")
        size = path.stat().st_size
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            start = int(a) if a else 0
            end = min(int(b), size - 1) if b else size - 1
        with open(path, "rb") as f:
            f.seek(start)
            data = f.read(end - start + 1)
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        if rng:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if urlparse(self.path).path != "/decide":
            return self.send("Not found", 404, "text/plain")
        n = int(self.headers.get("Content-Length", 0))
        f = {k: v[0] for k, v in parse_qs(self.rfile.read(n).decode()).items()}
        ch, clip, action = f.get("ch"), f.get("clip", ""), f.get("action")
        if ch in channels() and clip.isdigit() and action in ("approve", "reject"):
            run(ch, ["review", f"--{action}", clip, "--by", "owner (dashboard)"], capture=True)
        self.send_response(303)
        self.send_header("Location", f"/review?ch={ch}")
        self.end_headers()

    def log_message(self, *a):
        pass


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"clipnet dashboard on http://localhost:{PORT}  (data: {data_root()})  Ctrl+C to stop")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main())
