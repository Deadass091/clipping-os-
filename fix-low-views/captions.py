"""Animated word-by-word captions as ASS subtitles (rendered by libass inside FFmpeg).

Caption text is the transcript verbatim. Styling (case, dropping commas) never changes words.
"""
import json
import os
import re

from . import config
from .config import TEMPLATES

W, H = 1080, 1920


def load_template(name: str) -> dict:
    """name: a base template (bold_pop, clean_minimal, boxed_highlight) or "channel" for the
    active channel's caption style (channels/<id>/captions.json = a base plus overrides)."""
    if name == "channel":
        over = json.loads((config.CHANNELS_DIR / config.CHANNEL_ID / "captions.json").read_text(encoding="utf-8"))
        tpl = load_template(over.get("base", "bold_pop"))
        tpl.update({k: v for k, v in over.items() if k != "base"})
        tpl["name"] = f"{config.CHANNEL_ID}_style"
        return tpl
    return json.loads((TEMPLATES / f"{name}.json").read_text(encoding="utf-8"))


def _ts(t: float) -> str:
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _esc(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def _style_word(word: str, tpl: dict) -> str:
    w = word
    if tpl.get("strip_commas"):
        w = re.sub(r"[,;:]+$", "", w)
        w = re.sub(r"\.$", "", w) if not w.endswith("...") else w
    return w.upper() if tpl.get("uppercase") else w


def chunk(words: list[dict], tpl: dict) -> list[list[dict]]:
    chunks, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        text = " ".join(x["word"] for x in cur)
        nxt = words[i + 1] if i + 1 < len(words) else None
        brk = (len(cur) >= tpl["max_words"] or len(text) >= tpl["max_chars"]
               or re.search(r"[.!?,;:]$", w["word"]) or nxt is None or nxt["start"] - w["end"] > 0.45)
        if brk:
            chunks.append(cur)
            cur = []
    return chunks


def header(tpl: dict, title_mv: int = 215) -> str:
    title_mv = int(title_mv)
    return f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{tpl['font']},{tpl['size']},{tpl['primary']},&H000000FF,{tpl['outline_color']},&H80000000,0,0,0,0,100,100,0,0,{tpl['border_style']},{tpl['outline']},{tpl['shadow']},2,70,70,{tpl['margin_v']},1
Style: Banner,Inter ExtraBold,62,&H00111111,&H000000FF,&H00FFFFFF,&H00FFFFFF,0,0,0,0,100,100,0,0,3,18,0,8,90,90,230,1
Style: Credit,Inter SemiBold,34,&H40FFFFFF,&H000000FF,&H80000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,8,60,60,120,1
Style: Mark,Inter Bold,36,&H70FFFFFF,&H000000FF,&H90000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,60,60,150,1
Style: Meme,Inter ExtraBold,52,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,5,2,8,80,80,400,1
Style: Title,Inter Black,78,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,8,60,60,{title_mv},1
Style: Context,Inter SemiBold,40,&H00FFFFFF,&H000000FF,&H00502814,&H00502814,0,0,0,0,100,100,0,0,3,16,0,8,80,80,320,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


HILITE = "&H0000E6FF"   # yellow (ASS is BGR)


def story_title(headline: str, hi: str = HILITE) -> str:
    """Headline for the story bar: upper case, 2 lines, the punchline words in yellow.
    Words wrapped in *stars* are highlighted; with no stars, the last 2 words are."""
    words = headline.strip().split()
    starred = [i for i, w in enumerate(words) if w.startswith("*") or w.endswith("*")]
    hl = set(starred) if starred else set(range(max(0, len(words) - 2), len(words)))
    words = [w.strip("*").upper() for w in words]
    # break into two balanced lines
    best, cut = 1e9, len(words)
    for k in range(1, len(words)):
        d = abs(len(" ".join(words[:k])) - len(" ".join(words[k:])))
        if d < best:
            best, cut = d, k
    out = []
    for i, w in enumerate(words):
        t = _esc(w)
        out.append(f"{{\\c{hi}&}}{t}{{\\c&H00FFFFFF&}}" if i in hl else t)
        if i == cut - 1 and len(words) > 3:
            out.append("\\N")
    return " ".join(out).replace(" \\N ", "\\N")


def build_ass(words: list[dict], duration: float, tpl: dict, headline: str | None,
              credit: str | None, context: str | None = None, meme: str | None = None,
              story: bool = False) -> str:
    """words: already re-timed to the output timeline.
    meme: optional "text|cue" - a short funny line shown for 2.2 s from the first spoken word matching cue,
    in the blurred band above the video (never over a face or a logo)."""
    if story:   # captions sit on the lower third of the picture, bigger; no corner watermark
        tpl = dict(tpl, margin_v=tpl.get("story_margin_v", 590), size=tpl.get("story_size", 96),
                   max_words=min(tpl["max_words"], 3))
    lines = [header(tpl)]
    hi = tpl["highlight"]
    sc = tpl.get("active_scale", 100)
    # word pop animation: template key "pop_ms", or CLIPFORGE_CAPTION_POP=<ms> to try it on any style
    pop_ms = int(os.environ.get("CLIPFORGE_CAPTION_POP") or tpl.get("pop_ms", 0) or 0)
    chunks = chunk(words, tpl)
    for ci, ch in enumerate(chunks):
        end_chunk = ch[-1]["end"] + 0.12
        if ci + 1 < len(chunks):   # never overlap the next line (two stacked lines read out of order)
            end_chunk = min(end_chunk, chunks[ci + 1][0]["start"])
        for j, w in enumerate(ch):
            st = ch[0]["start"] if j == 0 else w["start"]
            en = ch[j + 1]["start"] if j + 1 < len(ch) else end_chunk
            parts = []
            for k, x in enumerate(ch):
                t = _esc(_style_word(x["word"], tpl))
                if k == j and pop_ms:   # pop: the active word lands big, then settles to its active scale
                    big = sc + 22
                    t = (f"{{\\c{hi}&\\fscx{big}\\fscy{big}\\t(0,{pop_ms},\\fscx{sc}\\fscy{sc})}}{t}"
                         f"{{\\c{tpl['primary']}&\\fscx100\\fscy100}}")
                elif k == j and (hi != tpl["primary"] or sc != 100):
                    t = f"{{\\c{hi}&\\fscx{sc}\\fscy{sc}}}{t}{{\\c{tpl['primary']}&\\fscx100\\fscy100}}"
                parts.append(t)
            pop = "{\\fad(40,0)}" if j == 0 else ""
            lines.append(f"Dialogue: 1,{_ts(st)},{_ts(en)},Cap,,0,0,0,,{pop}{' '.join(parts)}")
    if meme and "|" in meme:
        text, cue = meme.rsplit("|", 1)
        norm = lambda x: "".join(ch for ch in x.lower() if ch.isalnum())
        if cue.strip() == "@end":     # end card, e.g. "Part 2 on my page": last 2 s
            hit = {"start": max(duration - 2.0, 3.3)}
        else:
            hit = next((w for w in words if norm(w["word"]) == norm(cue)), None)
        if hit:
            st = hit["start"] if story else max(hit["start"], 3.3)   # after the opening headline banner
            lines.append(f"Dialogue: 2,{_ts(st)},{_ts(min(st + 2.2, duration))},Meme,,0,0,0,,"
                         f"{{\\fad(100,150)}}{_esc(text)}")
    if headline and story:    # the hook stays on screen from frame 0 to the end, like the top clips
        lines.append(f"Dialogue: 3,{_ts(0)},{_ts(duration + 1)},Title,,0,0,0,,{story_title(headline)}")
    elif headline and tpl.get("banner"):
        lines.append(f"Dialogue: 2,{_ts(0)},{_ts(min(3.2, duration))},Banner,,0,0,0,,"
                     f"{{\\fad(120,200)}}{_esc(headline)}")
    if context:   # news-style context card (date + source), shown for the first 4 seconds
        lines.append(f"Dialogue: 2,{_ts(0)},{_ts(min(4.0, duration))},Context,,0,0,0,,"
                     f"{{\\fad(150,250)}}{_esc(context)}")
    if credit:
        lines.append(f"Dialogue: 0,{_ts(0)},{_ts(duration)},Credit,,0,0,0,,{_esc(credit)}")
    if tpl.get("watermark") and config.BRAND_HANDLE and not story:
        lines.append(f"Dialogue: 0,{_ts(0)},{_ts(duration)},Mark,,0,0,0,,{_esc(config.BRAND_HANDLE)}")
    return "\n".join(lines) + "\n"


def cover_ass(text: str, sub: str | None, story: bool = False) -> str:
    if story:
        return (header({"font": "Inter Black", "size": 96, "primary": "&H00FFFFFF", "outline_color": "&H00000000",
                        "border_style": 1, "outline": 8, "shadow": 4, "margin_v": 330})
                + f"Dialogue: 1,0:00:00.00,0:00:05.00,Title,,0,0,0,,{story_title(text)}\n")
    tpl = {"font": "Inter Black", "size": 96, "primary": "&H00FFFFFF", "outline_color": "&H00000000",
           "border_style": 1, "outline": 8, "shadow": 4, "margin_v": 330}
    body = header(tpl) + f"Dialogue: 1,0:00:00.00,0:00:05.00,Cap,,0,0,0,,{_esc(text.upper())}\n"
    if sub:
        body += f"Dialogue: 0,0:00:00.00,0:00:05.00,Credit,,0,0,0,,{_esc(sub)}\n"
    return body
