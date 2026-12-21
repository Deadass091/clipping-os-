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
STORY_TOP = 460       # story layout: height of the black headline bar above the picture


# ---------- pause removal ----------


def venc_args(encoder=None, cq=None, preset=None) -> list[str]:
    """Video encoder arguments. x264 is the proven default; nvenc is opt-in (CLIPFORGE_ENCODER=nvenc)."""
    encoder = encoder or config.VIDEO_ENCODER
    if encoder == "nvenc":
        return ["-c:v", "h264_nvenc", "-preset", preset or config.NVENC_PRESET, "-tune", "hq",
                "-rc", "vbr", "-cq", str(cq if cq is not None else config.NVENC_CQ), "-b:v", "0",
                "-maxrate", "20M", "-bufsize", "40M", "-spatial-aq", "1", "-temporal-aq", "1",
                "-aq-strength", "8", "-rc-lookahead", "20", "-b_ref_mode", "middle", "-bf", "3",
                "-pix_fmt", "yuv420p", "-profile:v", "high"]
    return ["-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p", "-profile:v", "high"]


def hwdec_args() -> list[str]:
    return ["-hwaccel", "cuda"] if config.HW_DECODE == "cuda" else []

def _overlay_present(path, start, end, probe=None, samples=6) -> bool:
    """True if a burned-in stream overlay (white text block) shows in the probe rect in any sampled frame.
    probe = {"rect": "w:h:x:y", "min_white": 0.04}; no probe means assume present."""
    if not probe:
        return True
    import subprocess
    w, h, _, _ = (int(v) for v in probe["rect"].split(":"))
    for i in range(samples):
        t = start + (end - start) * (i + 0.5) / samples
        raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{t:.2f}", "-i", str(path), "-frames:v", "1",
                              "-vf", f"crop={probe['rect']},format=gray", "-f", "rawvideo", "-"],
                             capture_output=True).stdout
        if raw and sum(1 for b in raw if b > 225) / len(raw) >= probe.get("min_white", 0.04) \
                and sum(1 for b in raw if b < 35) / len(raw) >= probe.get("min_dark", 0.06):   # white text + black outline
            return True
    return False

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


FILLERS = {"um", "uh", "erm", "uhh", "umm", "hmm", "mm"}


def refine_intervals(ivs, ws, src, start, end, min_quiet=0.6, keep=0.15, hop=0.05):
    """Trim v2: drop stand-alone filler words and cut quiet stretches (> min_quiet s, 12 dB under the clip's
    speech level) inside the kept intervals down to `keep` s. Returns new intervals on the same timeline."""
    import subprocess
    import numpy as np
    sr = 16000
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{end - start + 0.4:.3f}",
                          "-i", str(src), "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"], capture_output=True).stdout
    x = np.frombuffer(raw, np.float32)
    n = int(hop * sr)
    if len(x) < n * 4:
        return ivs
    db = 20 * np.log10(np.sqrt((x[: len(x) // n * n].reshape(-1, n) ** 2).mean(axis=1)) + 1e-7)
    speech_level = np.percentile(db, 80)
    quiet = db < speech_level - 12
    cuts = []
    i = 0
    while i < len(quiet):                       # quiet runs -> cut the middle, keep `keep` s of air
        if quiet[i]:
            j = i
            while j < len(quiet) and quiet[j]:
                j += 1
            a, b = i * hop, j * hop
            if b - a > min_quiet:
                cuts.append((a + keep / 2, b - keep / 2))
            i = j
        else:
            i += 1
    for w in ws:                                # stand-alone fillers
        if w["word"].strip(" ,.?!-").lower() in FILLERS:
            cuts.append((w["start"] - start - 0.02, w["end"] - start + 0.02))
    out = []
    for s0, e0 in ivs:
        segs = [(s0, e0)]
        for c0, c1 in cuts:
            nxt = []
            for a, b in segs:
                if c1 <= a or c0 >= b:
                    nxt.append((a, b))
                    continue
                if c0 > a:
                    nxt.append((a, c0))
                if c1 < b:
                    nxt.append((c1, b))
            segs = nxt
        out += [(a, b) for a, b in segs if b - a > 0.08]
    return out or ivs


def snap_word_starts(ws, src, start, end, min_gap=0.15, win=0.22, hop=0.005):
    """Caption sync: Whisper word times drift +-100-200 ms. For words that follow a pause (where a word onset is
    acoustically clear), move the start to the real energy onset (10 dB rise) within +-win. Later words in the same
    phrase shift with their anchor, so a whole phrase is corrected, never reordered. Returns new word dicts."""
    import subprocess
    import numpy as np
    sr = 16000
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{end - start + 0.4:.3f}",
                          "-i", str(src), "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"], capture_output=True).stdout
    x = np.frombuffer(raw, np.float32)
    n = int(hop * sr)
    if len(x) < n * 10 or not ws:
        return ws
    db = 10 * np.log10((x[: len(x) // n * n].reshape(-1, n) ** 2).mean(axis=1) + 1e-9)
    db = np.convolve(db, np.ones(4) / 4, mode="same")
    floor = np.percentile(db, 30) + 6
    out, shift = [], 0.0
    for i, w in enumerate(ws):
        w = dict(w)
        t = w["start"] - start
        if i == 0 or t - (ws[i - 1]["end"] - start) >= min_gap:
            a, b = max(0, int((t - win) / hop)), min(len(db) - 1, int((t + win) / hop))
            seg = db[a:b]
            shift = 0.0
            if len(seg) > 4:
                thr = max(np.percentile(seg, 10) + 10, floor)
                idx = np.where((seg[1:] >= thr) & (seg[:-1] < thr))[0]
                if len(idx):
                    c = (a + idx + 1) * hop
                    shift = float(c[np.argmin(np.abs(c - t))]) - t
        w["start"] = w["start"] + shift
        w["end"] = max(w["end"] + shift, w["start"] + 0.05)
        if out and w["start"] < out[-1]["start"] + 0.04:
            w["start"] = out[-1]["start"] + 0.04
        out.append(w)
    return out


def punch_times(src, start, end, z=2.0, gap=3.0, limit=8):
    """Gameplay style: moments for a punch-in zoom = loud, bright audio bursts (gunshots, crashes, shouting),
    at least `gap` s apart. Times are relative to the clip start (source timeline, before cuts)."""
    from .detect_v2 import audio_signals
    import numpy as np
    t, loud, burst = audio_signals(src, start, end)
    sc = np.asarray(burst) + 0.5 * np.asarray(loud)
    out = []
    for i in np.argsort(-sc):
        if sc[i] < z or len(out) >= limit:
            break
        if all(abs(t[i] - o) >= gap for o in out):
            out.append(float(t[i]))
    return sorted(o - start for o in out)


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
def face_detector(kind=None):
    """Returns detect(bgr_small) -> [(x, y, w, h, score)]. kind: "haar" (default) or "yunet" (CNN, OpenCV zoo
    model in models/yunet; finds profile, small and dim faces Haar misses)."""
    import cv2
    kind = (kind or config.FACE_DETECTOR)
    model = ROOT / "models" / "yunet" / "face_detection_yunet_2023mar.onnx"
    if kind == "yunet" and model.exists():
        net = cv2.FaceDetectorYN.create(str(model), "", (320, 320), 0.7, 0.3, 50)

        def detect(img):
            net.setInputSize((img.shape[1], img.shape[0]))
            _, f = net.detect(img)
            return [] if f is None else [(int(a[0]), int(a[1]), int(a[2]), int(a[3]), float(a[14])) for a in f
                                         if a[2] >= 24]
        return detect
    casc = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")

    def detect(img):
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        return [(x, y, w, h, 1.0) for x, y, w, h in casc.detectMultiScale(g, 1.1, 5, minSize=(48, 48))]
    return detect


def face_track(path, start, end, step=0.5, kind=None):
    """Return [(t_rel, cx_norm or None, n_faces)] sampled every `step` seconds."""
    import cv2
    detect = face_detector(kind)
    cap = cv2.VideoCapture(str(path))
    out, t = [], start
    while t <= end:
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, frame = cap.read()
        if not ok:
            break
        h, w = frame.shape[:2]
        small = cv2.resize(frame, (960, int(960 * h / w)))
        faces = detect(small)
        if len(faces):
            x, y, fw, fh, _ = max(faces, key=lambda f: f[2] * f[3])
            out.append((t - start, (x + fw / 2) / small.shape[1], len(faces)))
        else:
            out.append((t - start, None, 0))
        t += step
    cap.release()
    return out


def face_groups(path, start, end, step=0.5, kind=None):
    """Story layout: per sample, the left and right edge (normalised) of ALL faces plus the centre of the
    biggest face. Returns [(t_rel, left, right, big_cx)] for samples with a face."""
    import cv2
    detect = face_detector(kind)
    cap = cv2.VideoCapture(str(path))
    out, t = [], start
    while t <= end:
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, frame = cap.read()
        if not ok:
            break
        h, w = frame.shape[:2]
        small = cv2.resize(frame, (960, int(960 * h / w)))
        faces = [f for f in detect(small) if f[2] >= 0.04 * small.shape[1]]   # skip tiny background faces
        if faces:
            big = max(faces, key=lambda f: f[2] * f[3])
            out.append((t - start, min(f[0] for f in faces) / small.shape[1],
                        max(f[0] + f[2] for f in faces) / small.shape[1], (big[0] + big[2] / 2) / small.shape[1]))
        t += step
    cap.release()
    return out


def story_crop(groups, src_w, src_h):
    """One steady crop for the story layout. 4:5 when every face fits with margin (fills the most screen),
    1:1 when two people sit side by side, otherwise 4:5 on the biggest face (usually the streamer).
    Returns (crop_w, crop_h, x)."""
    if groups:
        left = statistics.median(g[1] for g in groups)
        right = statistics.median(g[2] for g in groups)
        big = statistics.median(g[3] for g in groups)
    else:
        left, right, big = 0.40, 0.60, 0.5      # no face found: centre of the frame
    spread = (right - left) * src_w
    w45 = int(src_h * 4 / 5) // 2 * 2
    if spread * 1.2 <= w45:
        crop_w, cx = w45, (left + right) / 2
    elif spread * 1.05 <= src_h:
        crop_w, cx = src_h // 2 * 2, (left + right) / 2
    else:
        crop_w, cx = w45, big
    crop_w = min(crop_w, src_w // 2 * 2)
    x = int(min(max(cx * src_w - crop_w / 2, 0), src_w - crop_w))
    return crop_w, src_h, x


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
    if config.TRIM_MODE == "v2":
        ivs = refine_intervals(ivs, ws, asset["path"], start, end)
    out_dur = sum(e - s for s, e in ivs)
    cap_ws = snap_word_starts(ws, asset["path"], start, end) if config.CAPTION_SNAP else ws
    words = [{"word": w["word"], "start": remap(w["start"] - start, ivs),
              "end": remap(w["end"] - start, ivs)} for w in cap_ws]

    outdir = OUT / f"clip_{clip_id}"
    outdir.mkdir(parents=True, exist_ok=True)
    ass_path = outdir / f"{template}.ass"
    context = None
    if config.channel().get("context_card"):
        context = f"CONTEXT: {cr['title'] or 'Source'} | {cr['name']} | {(cr['created_at'] or '')[:10]}"
    is_story = (layout or tpl.get("layout", "auto")) == "story"
    ass_path.write_text(build_ass(words, out_dur, tpl, clip["headline"] or clip["hook"],
                                   None if is_story else f"via {cr['name']}", context,
                                   clip["meme"] if "meme" in clip.keys() else None, story=is_story),
                        encoding="utf-8")

    layout = layout or tpl.get("layout", "auto")
    plan = None
    story = None
    if layout == "story":
        story = story_crop(face_groups(asset["path"], start, end), asset["width"], asset["height"])
    if story:
        pass
    elif layout in ("auto", "track"):
        plan = crop_plan(face_track(asset["path"], start, end), asset["width"], asset["height"])
    if story:
        # Story layout (what the top Clix clips use): black canvas, headline bar on top for the whole clip,
        # the picture cropped tight (4:5 or 1:1) and big, no blurred filler. Every other kept segment gets a
        # 10% punch-in so the frame changes every few seconds.
        s_w, s_h, s_x = story
        vw = 1080
        vh = int(round(1080 * s_h / s_w / 2)) * 2
        video = (f"[0:v]fps=30,crop={s_w}:{s_h}:{s_x}:0,scale={vw}:{vh}:flags=lanczos,setsar=1[v0];")
        layout_used = f"story {s_w}x{s_h}"
    elif plan:
        crop_w, keys = plan
        video = (f"[0:v]{'fps=30,' if config.GRAPH_MODE == 'fast' else ''}crop=w={crop_w}:h={asset['height']}:x='{x_expr(keys)}':y=0,"
                 f"scale=1080:1920:flags=lanczos,setsar=1,fps=30[v0];")
        layout_used = "speaker_track"
    elif layout == "gameplay":
        # GTA / gameplay style: no face tracking. Square centre (action) crop, big on screen, over its own
        # blurred copy; punch-in zooms (12%, 0.5 s ease in/out) on audio bursts.
        pts = punch_times(asset["path"], start, end)
        zexpr = "+".join(f"0.12*max(0,1-abs(it-{c:.2f})/0.25)" for c in pts) or "0"
        video = ("[0:v]fps=30,split[bgs][fgs];"
                 "[bgs]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,boxblur=6:2,"
                 "scale=1080:1920:flags=bilinear,eq=brightness=-0.12[bg];"
                 "[fgs]crop=ih:ih:(iw-ih)/2:0,scale=1080:1080:flags=lanczos,"
                 f"zoompan=z='1+{zexpr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s=1080x1080:fps=30[fg];"
                 "[bg][fg]overlay=0:(H-h)/2-60,setsar=1[v0];")
        layout_used = f"gameplay ({len(pts)} punch-ins)"
    elif asset["width"] / asset["height"] <= 9 / 16 + 0.01:
        video = "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,fps=30[v0];"
        layout_used = "native_vertical"
    else:
        # Campaign option pad_source_crop "w:h:x:y" trims a burned-in stream overlay (sub counter, team logo)
        # off the source before it is padded, instead of blurring a box that can land on a face.
        _camp = config.campaign(cr["campaign"]) if cr["campaign"] else None
        pad_crop = ""
        if _camp and _camp.get("pad_source_crop") and _overlay_present(asset["path"], start, end,
                                                                      _camp.get("overlay_probe")):
            pad_crop = f"crop={_camp['pad_source_crop']},"
        if config.GRAPH_MODE == "fast":   # same look: blur at quarter size, 30 fps before the split
            video = ("[0:v]fps=30,split[bgs][fgs];"
                     "[bgs]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,boxblur=6:2,"
                     "scale=1080:1920:flags=bilinear,eq=brightness=-0.10[bg];")
        else:
            video = ("[0:v]split[bgs][fgs];"
                     "[bgs]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
                     "boxblur=24:2,eq=brightness=-0.10[bg];")
        video += (
                  f"[fgs]{pad_crop}scale=1080:-2:flags=lanczos[fg];"
                  "[bg][fg]overlay=(W-w)/2:(H-h)/2-80,setsar=1,fps=30[v0];")
        layout_used = "blur_pad"

    n = len(ivs)
    g = [video, f"[v0]split={n}" + "".join(f"[vs{i}]" for i in range(n)) + ";",
         "[0:a]aresample=48000,asplit=" + str(n) + "".join(f"[as{i}]" for i in range(n)) + ";"]
    for i, (s, e) in enumerate(ivs):
        punch = (f",crop=iw/1.10:ih/1.10,scale={vw}:{vh}:flags=lanczos,setsar=1"
                 if story and i % 2 == 1 and e - s > 1.2 else "")
        g.append(f"[vs{i}]trim=start={s:.3f}:end={e:.3f},setpts=PTS-STARTPTS{punch}[v{i}];")
        g.append(f"[as{i}]atrim=start={s:.3f}:end={e:.3f},asetpts=PTS-STARTPTS,"
                 f"afade=t=in:d=0.02,afade=t=out:st={max(e - s - 0.03, 0):.3f}:d=0.03[a{i}];")
    if story:
        g.append("".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[vraw][ac];")
        g.append(f"[vraw]pad=1080:1920:0:{STORY_TOP}:black[vc];")
    else:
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
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *hwdec_args(),
         "-ss", f"{start:.3f}", "-t", f"{end - start + 0.4:.3f}", "-i", asset["path"],
         *(["-i", logo] if logo else []),
         *filter_script_args(graph), "-map", "[vout]", "-map", "[aout]",
         *venc_args(), "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)], cwd=ROOT)

    # Cover: a clean frame from the source (no burned-in captions) + headline text.
    ct = min((end - start) / 2, 6.0)
    if story:
        s_w, s_h, s_x = story
        cvf = f"crop={s_w}:{s_h}:{s_x}:0,scale=1080:-2:flags=lanczos,pad=1080:1920:0:{STORY_TOP}:black"
    elif plan:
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
    cov_ass.write_text(cover_ass(title, None if story else f"via {cr['name']}", story=bool(story)),
                       encoding="utf-8")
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
