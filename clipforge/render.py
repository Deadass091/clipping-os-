"""Render a clip: pause removal, 9:16 speaker reframing, captions, audio clean-up, cover."""
import statistics
from pathlib import Path

from . import db, rights
from .captions import build_ass, cover_ass, load_template
from . import config
from .config import OUT, ROOT
from .media import ff_path, filter_script_args, run

FONTS = ROOT / "fonts"
from .transcribe import load_words

MAX_PAUSE = 0.45      # silences longer than this are shortened
KEEP_PAD = 0.12       # seconds of air kept either side of a cut


# ---------- pause removal ----------
def keep_intervals(words, start, end):
    """Speech intervals relative to clip start, with long pauses squeezed out."""
    ws = [w for w in words if w["start"] >= start - 0.05 and w["end"] <= end + 0.05]
    if not ws:
        return [(0.0, end - start)], ws
    ivs = []
    cs, ce = max(0.0, ws[0]["start"] - start - KEEP_PAD), ws[0]["end"] - start
    for w in ws[1:]:
        s, e = w["start"] - start, w["end"] - start
        if s - ce > MAX_PAUSE:
            ivs.append((cs, ce + KEEP_PAD))
            cs = s - KEEP_PAD
        ce = e
    ivs.append((cs, min(ce + 0.3, end - start + 0.3)))
    return ivs, ws


def remap(t_rel, ivs):
    """Map a time on the clip's source timeline to the output timeline."""
    acc = 0.0
    for s, e in ivs:
        if t_rel < s:
            return acc
        if t_rel <= e:
            return acc + (t_rel - s)
        acc += e - s
    return acc


# ---------- reframing ----------
def face_track(path, start, end, step=0.5):
    """Return [(t_rel, cx_norm or None, n_faces)] sampled every `step` seconds."""
    import cv2
    casc = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    cap = cv2.VideoCapture(str(path))
    out, t = [], start
    while t <= end:
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, frame = cap.read()
        if not ok:
            break
        h, w = frame.shape[:2]
        small = cv2.resize(frame, (960, int(960 * h / w)))
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        faces = casc.detectMultiScale(gray, 1.1, 5, minSize=(48, 48))
        if len(faces):
            x, y, fw, fh = max(faces, key=lambda f: f[2] * f[3])
            out.append((t - start, (x + fw / 2) / small.shape[1], len(faces)))
        else:
            out.append((t - start, None, 0))
        t += step
    cap.release()
    return out


def crop_plan(track, src_w, src_h):
    """Hold the camera still on the speaker; move only when they clearly move (no jittery panning)."""
    crop_w = int(src_h * 9 / 16) // 2 * 2
    if crop_w >= src_w:
        return None
    seen = [c for _, c, _ in track if c is not None]
    if len(seen) < max(2, 0.3 * len(track)):
        return None   # no reliable speaker -> fall back to blurred-background layout
    half = crop_w / 2 / src_w
    filled, last = [], statistics.median(seen)
    for t, c, _ in track:
        last = c if c is not None else last
        filled.append((t, min(max(last, half), 1 - half)))
    keys, hold = [(0.0, filled[0][1])], filled[0][1]
    win = []
    for t, c in filled:
        win.append(c)
        win = win[-3:]
        m = statistics.median(win)
        if abs(m - hold) > 0.10 and len(win) == 3:
            keys.append((t, hold))           # stay until now
            keys.append((t + 0.35, m))       # then a quick, eased reposition
            hold = m
    return crop_w, [(t, round(cx * src_w - crop_w / 2)) for t, cx in keys]


def x_expr(keys):
    expr = str(keys[-1][1])
    for (t0, x0), (t1, x1) in reversed(list(zip(keys, keys[1:]))):
        if x0 == x1:
            seg = str(x0)
        else:
            seg = f"{x0}+({x1}-{x0})*(t-{t0:.2f})/{max(t1 - t0, 0.01):.2f}"
        expr = f"if(lt(t,{t1:.2f}),{seg},{expr})"
    return expr


# ---------- main ----------
def render(clip_id: int, template: str | None = None, layout: str | None = None) -> str:
    template = template or ("channel" if config.CHANNEL_ID else "bold_pop")
    with db.connect() as c:
        clip = c.execute("SELECT * FROM clips WHERE id=?", (clip_id,)).fetchone()
        asset = c.execute("SELECT * FROM assets WHERE id=?", (clip["asset_id"],)).fetchone()
        cr = c.execute("""SELECT cr.name, s.attribution, s.title, s.url, s.created_at, s.campaign FROM sources s
                          JOIN creators cr ON cr.id=s.creator_id WHERE s.id=?""", (asset["source_id"],)).fetchone()
    rights.check(asset["source_id"])
    tpl = load_template(template)
    start, end = clip["start"], clip["end"]
    ivs, ws = keep_intervals(load_words(clip["asset_id"]), start, end)
    out_dur = sum(e - s for s, e in ivs)
    words = [{"word": w["word"], "start": remap(w["start"] - start, ivs),
              "end": remap(w["end"] - start, ivs)} for w in ws]

    outdir = OUT / f"clip_{clip_id}"
    outdir.mkdir(parents=True, exist_ok=True)
    ass_path = outdir / f"{template}.ass"
    context = None
    if config.channel().get("context_card"):
        context = f"CONTEXT: {cr['title'] or 'Source'} | {cr['name']} | {(cr['created_at'] or '')[:10]}"
    ass_path.write_text(build_ass(words, out_dur, tpl, clip["headline"], f"via {cr['name']}", context),
                        encoding="utf-8")

    layout = layout or tpl.get("layout", "auto")
    plan = None
    if layout in ("auto", "track"):
        plan = crop_plan(face_track(asset["path"], start, end), asset["width"], asset["height"])
    if plan:
        crop_w, keys = plan
        video = (f"[0:v]crop=w={crop_w}:h={asset['height']}:x='{x_expr(keys)}':y=0,"
                 f"scale=1080:1920:flags=lanczos,setsar=1,fps=30[v0];")
        layout_used = "speaker_track"
    elif asset["width"] / asset["height"] <= 9 / 16 + 0.01:
        video = "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,fps=30[v0];"
        layout_used = "native_vertical"
    else:
        video = ("[0:v]split[bgs][fgs];"
                 "[bgs]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
                 "boxblur=24:2,eq=brightness=-0.10[bg];"
                 "[fgs]scale=1080:-2:flags=lanczos[fg];"
                 "[bg][fg]overlay=(W-w)/2:(H-h)/2-80,setsar=1,fps=30[v0];")
        layout_used = "blur_pad"

    n = len(ivs)
    g = [video, f"[v0]split={n}" + "".join(f"[vs{i}]" for i in range(n)) + ";",
         "[0:a]aresample=48000,asplit=" + str(n) + "".join(f"[as{i}]" for i in range(n)) + ";"]
    for i, (s, e) in enumerate(ivs):
        g.append(f"[vs{i}]trim=start={s:.3f}:end={e:.3f},setpts=PTS-STARTPTS[v{i}];")
        g.append(f"[as{i}]atrim=start={s:.3f}:end={e:.3f},asetpts=PTS-STARTPTS,"
                 f"afade=t=in:d=0.02,afade=t=out:st={max(e - s - 0.03, 0):.3f}:d=0.03[a{i}];")
    g.append("".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[vc][ac];")
    camp = config.campaign(cr["campaign"])
    logo = camp.get("logo") if camp else None
    if logo:
        lw = int(camp.get("logo_width", 220)); mx = int(camp.get("logo_margin_x", 40))
        my = int(camp.get("logo_margin_y", 360))
        pos = {"br": f"W-w-{mx}:H-h-{my}", "bl": f"{mx}:H-h-{my}",
               "tr": f"W-w-{mx}:{my}", "tl": f"{mx}:{my}"}[camp.get("logo_position", "br")]
        g.append(f"[vc]ass={ff_path(ass_path, ROOT)}:fontsdir={ff_path(FONTS, ROOT)}[vt];")
        g.append(f"[1:v]scale={lw}:-1,format=rgba[lg];[vt][lg]overlay={pos}:format=auto:eof_action=repeat[vout];")
    else:
        g.append(f"[vc]ass={ff_path(ass_path, ROOT)}:fontsdir={ff_path(FONTS, ROOT)}[vout];")
    g.append("[ac]highpass=f=80,afftdn=nf=-28,acompressor=threshold=-20dB:ratio=3:attack=5:release=120,"
             "loudnorm=I=-14:TP=-1.5:LRA=9,aresample=48000[aout]")
    graph = outdir / "graph.txt"
    graph.write_text("\n".join(g), encoding="utf-8")

    out = outdir / f"clip_{clip_id}_{template}.mp4"
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
         "-ss", f"{start:.3f}", "-t", f"{end - start + 0.4:.3f}", "-i", asset["path"],
         *(["-i", logo] if logo else []),
         *filter_script_args(graph), "-map", "[vout]", "-map", "[aout]",
         "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p",
         "-profile:v", "high", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)], cwd=ROOT)

    # Cover: a clean frame from the source (no burned-in captions) + headline text.
    ct = min((end - start) / 2, 6.0)
    if plan:
        cx = next((x for t, x in reversed(keys) if t <= ct), keys[0][1])
        cvf = f"crop={crop_w}:{asset['height']}:{cx}:0,scale=1080:1920:flags=lanczos"
    elif layout_used == "native_vertical":
        cvf = "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920"
    else:
        cvf = ("split[b][f];[b]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
               "boxblur=24:2,eq=brightness=-0.10[bg];[f]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2-80")
    cover = outdir / f"cover_{template}.jpg"
    cov_ass = outdir / "cover.ass"
    title = clip["headline"] or clip["hook"]
    if len(title) > 60:
        title = title[:60].rsplit(" ", 1)[0] + "..."
    cov_ass.write_text(cover_ass(title, f"via {cr['name']}"), encoding="utf-8")
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{start + ct:.2f}",
         "-i", asset["path"], "-frames:v", "1", "-filter_complex",
         f"[0:v]{cvf},ass={ff_path(cov_ass, ROOT)}:fontsdir={ff_path(FONTS, ROOT)}",
         "-q:v", "2", str(cover)], cwd=ROOT)

    with db.connect() as c:
        c.execute("UPDATE clips SET status='rendered', template=?, output_path=?, cover_path=? WHERE id=?",
                  (template, str(out), str(cover), clip_id))
    db.log("clip.render", {"clip": clip_id, "template": template, "layout": layout_used,
                           "campaign": cr["campaign"],
                           "pauses_removed_s": round((end - start) - out_dur, 2)})
    return str(out)
