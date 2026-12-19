"""Animated word-by-word captions as ASS subtitles (rendered by libass inside FFmpeg).

Caption text is the transcript verbatim. Styling (case, dropping commas) never changes words.
"""
import json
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


def header(tpl: dict) -> str:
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
Style: Context,Inter SemiBold,40,&H00FFFFFF,&H000000FF,&H00502814,&H00502814,0,0,0,0,100,100,0,0,3,16,0,8,80,80,320,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def build_ass(words: list[dict], duration: float, tpl: dict, headline: str | None,
              credit: str | None, context: str | None = None) -> str:
    """words: already re-timed to the output timeline."""
    lines = [header(tpl)]
    hi = tpl["highlight"]
    sc = tpl.get("active_scale", 100)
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
                if k == j and (hi != tpl["primary"] or sc != 100):
                    t = f"{{\\c{hi}&\\fscx{sc}\\fscy{sc}}}{t}{{\\c{tpl['primary']}&\\fscx100\\fscy100}}"
                parts.append(t)
            pop = "{\\fad(40,0)}" if j == 0 else ""
            lines.append(f"Dialogue: 1,{_ts(st)},{_ts(en)},Cap,,0,0,0,,{pop}{' '.join(parts)}")
    if headline and tpl.get("banner"):
        lines.append(f"Dialogue: 2,{_ts(0)},{_ts(min(3.2, duration))},Banner,,0,0,0,,"
                     f"{{\\fad(120,200)}}{_esc(headline)}")
    if context:   # news-style context card (date + source), shown for the first 4 seconds
        lines.append(f"Dialogue: 2,{_ts(0)},{_ts(min(4.0, duration))},Context,,0,0,0,,"
                     f"{{\\fad(150,250)}}{_esc(context)}")
    if credit:
        lines.append(f"Dialogue: 0,{_ts(0)},{_ts(duration)},Credit,,0,0,0,,{_esc(credit)}")
    if tpl.get("watermark") and config.BRAND_HANDLE:
        lines.append(f"Dialogue: 0,{_ts(0)},{_ts(duration)},Mark,,0,0,0,,{_esc(config.BRAND_HANDLE)}")
    return "\n".join(lines) + "\n"


def cover_ass(text: str, sub: str | None) -> str:
    tpl = {"font": "Inter Black", "size": 96, "primary": "&H00FFFFFF", "outline_color": "&H00000000",
           "border_style": 1, "outline": 8, "shadow": 4, "margin_v": 330}
    body = header(tpl) + f"Dialogue: 1,0:00:00.00,0:00:05.00,Cap,,0,0,0,,{_esc(text.upper())}\n"
    if sub:
        body += f"Dialogue: 0,0:00:00.00,0:00:05.00,Credit,,0,0,0,,{_esc(sub)}\n"
    return body
