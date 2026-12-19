"""Find the strongest moments.

Clips are always time ranges over the real transcript, cut on sentence boundaries.
The optional Claude ranker only picks sentence index ranges and writes packaging
headlines; it can never insert, reorder or reword what the speaker said.
"""
import json
import os
import re

from . import db
from . import config
from .config import LLM_MODEL
from .transcribe import load_words

BANDS = {"short": (15, 30), "medium": (30, 60), "long": (60, 90)}

HOOK_WORDS = {
    "secret", "mistake", "never", "nobody", "everyone", "truth", "actually", "biggest",
    "worst", "best", "million", "billion", "money", "rich", "broke", "failed", "fired",
    "quit", "crazy", "insane", "honestly", "why", "how", "stop", "wrong", "lesson",
    "regret", "advice", "rule", "realised", "realized", "changed", "hardest", "first",
}
EMOTION_WORDS = {"love", "hate", "afraid", "scared", "cried", "laugh", "angry", "proud",
                 "terrified", "shocked", "amazing", "incredible", "unbelievable", "funny"}
DEPENDENT_OPENERS = {"that", "this", "it", "they", "he", "she", "those", "these", "which", "then"}
WEAK_OPENERS = {"and", "so", "but", "um", "uh", "yeah", "like", "because", "which", "or"}


def sentences(words: list[dict]) -> list[dict]:
    out, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        gap = words[i + 1]["start"] - w["end"] if i + 1 < len(words) else 99
        if re.search(r"[.!?]['\"]?$", w["word"]) or gap > 1.2:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return [{"i": n, "start": s[0]["start"], "end": s[-1]["end"],
             "text": " ".join(w["word"] for w in s), "words": s} for n, s in enumerate(out)]


def _tokens(text):
    return re.findall(r"[a-z']+", text.lower())


def score_window(sents: list[dict]) -> tuple[float, str]:
    first = sents[0]["text"]
    toks = _tokens(" ".join(s["text"] for s in sents))
    ftoks = _tokens(first)
    dur = sents[-1]["end"] - sents[0]["start"]
    speech = sum(s["end"] - s["start"] for s in sents)
    reasons, score = [], 0.0
    hook_words = HOOK_WORDS | set(config.channel().get("hook_words", []))
    hook = len(set(ftoks) & hook_words)
    if first.strip().endswith("?"):
        hook += 1.5
    if re.search(r"\d", first):
        hook += 1
    if ftoks and ftoks[0] in {"you", "your", "i", "the", "most", "if", "what", "why", "how", "never", "nobody"}:
        hook += 0.5
    if ftoks and ftoks[0] in WEAK_OPENERS:
        hook -= 1.5
        reasons.append("weak opener")
    if ftoks and ftoks[0] in DEPENDENT_OPENERS:
        hook -= 1.0
        reasons.append("needs prior context")
    score += 2.0 * hook
    if hook > 1:
        reasons.append("strong hook")
    emo = len([t for t in toks if t in EMOTION_WORDS]) + 0.5 * len([t for t in toks if t in HOOK_WORDS])
    score += min(emo, 6) * 0.6
    contrast = len([t for t in toks if t in {"but", "however", "actually", "instead", "until"}])
    score += min(contrast, 3) * 0.5
    if contrast:
        reasons.append("contrast/turn")
    density = speech / dur if dur else 0
    score += 3 * density
    if density < 0.7:
        reasons.append("pausy")
    if sents[-1]["text"].strip()[-1:] in ".!?":
        score += 1
    else:
        score -= 1
    low_conf = [w for s in sents for w in s["words"] if w.get("prob", 1) < 0.4]
    score -= 0.2 * len(low_conf)
    return round(score, 2), ", ".join(reasons) or "steady"


def candidates(words, band="medium", top=5):
    lo, hi = BANDS[band]
    sents = sentences(words)
    cands = []
    for a in range(len(sents)):
        for b in range(a, len(sents)):
            dur = sents[b]["end"] - sents[a]["start"]
            if dur > hi:
                break
            if dur >= lo:
                sc, why = score_window(sents[a:b + 1])
                cands.append({"a": a, "b": b, "start": sents[a]["start"], "end": sents[b]["end"],
                              "score": sc, "reason": why, "band": band})
    cands.sort(key=lambda c: -c["score"])
    chosen = []
    for c in cands:   # non-max suppression: no two picks overlap by >30%
        if all(_overlap(c, k) < 0.3 for k in chosen):
            chosen.append(c)
        if len(chosen) >= top:
            break
    for c in chosen:
        c["hook"] = sents[c["a"]]["text"]
        c["transcript"] = " ".join(s["text"] for s in sents[c["a"]:c["b"] + 1])
    return chosen, sents


def _overlap(x, y):
    inter = max(0, min(x["end"], y["end"]) - max(x["start"], y["start"]))
    return inter / min(x["end"] - x["start"], y["end"] - y["start"])


def llm_rank(sents, band, top, creator_name):
    """Ask Claude to pick sentence ranges. Returns None when no API credential is set."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return None
    import anthropic
    lo, hi = BANDS[band]
    numbered = "\n".join(f"[{s['i']}] ({s['start']:.1f}-{s['end']:.1f}s) {s['text']}" for s in sents)
    schema = {"type": "object", "additionalProperties": False, "required": ["clips"],
              "properties": {"clips": {"type": "array", "items": {
                  "type": "object", "additionalProperties": False,
                  "required": ["first", "last", "headline", "why"],
                  "properties": {"first": {"type": "integer"}, "last": {"type": "integer"},
                                 "headline": {"type": "string"}, "why": {"type": "string"}}}}}}
    client = anthropic.Anthropic()
    resp = client.beta.messages.create(
        model=LLM_MODEL, max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema}},
        system=("You are a senior short-form video editor. Pick self-contained moments from a "
                "transcript that would perform as vertical shorts: a strong opening line, a clear "
                "idea/story/argument, and a satisfying end. Choose by sentence index only. Never "
                "pick a range whose meaning depends on missing context or that would misrepresent "
                "the speaker. Headlines must be accurate summaries, not fabricated quotes."),
        messages=[{"role": "user", "content":
                   f"Channel: {config.channel().get('name', 'clips')} - {config.channel().get('topic', '')}\n"
                   f"Speaker/show: {creator_name}\nTarget length: {lo}-{hi} seconds.\n"
                   f"Return up to {top} non-overlapping clips.\n\nTranscript:\n{numbered}"}],
    )
    if resp.stop_reason == "refusal":
        return None
    text = next(b.text for b in resp.content if b.type == "text")
    picks = []
    for p in json.loads(text)["clips"]:
        a, b = p["first"], p["last"]
        if not (0 <= a <= b < len(sents)):
            continue
        dur = sents[b]["end"] - sents[a]["start"]
        if not (lo * 0.8 <= dur <= hi * 1.1):
            continue
        sc, why = score_window(sents[a:b + 1])
        picks.append({"a": a, "b": b, "start": sents[a]["start"], "end": sents[b]["end"],
                      "score": sc, "reason": f"AI: {p['why']} | {why}", "band": band,
                      "headline": p["headline"], "hook": sents[a]["text"],
                      "transcript": " ".join(s["text"] for s in sents[a:b + 1])})
    return picks or None


def find(asset_id: int, bands=None, top=3, use_llm=True) -> list[int]:
    bands = bands or tuple(config.channel().get("bands", ("short", "medium")))
    words = load_words(asset_id)
    with db.connect() as c:
        cr = c.execute("""SELECT cr.name FROM assets a JOIN sources s ON s.id=a.source_id
                          JOIN creators cr ON cr.id=s.creator_id WHERE a.id=?""", (asset_id,)).fetchone()
    ids = []
    for band in bands:
        picks, sents = candidates(words, band, top)
        if use_llm:
            picks = llm_rank(sents, band, top, cr["name"]) or picks
        with db.connect() as c:
            for p in picks:
                cur = c.execute("""INSERT INTO clips (asset_id, start, end, band, score, hook, headline,
                                   reason, transcript, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                                (asset_id, p["start"], p["end"], band, p["score"], p["hook"],
                                 p.get("headline"), p["reason"], p["transcript"], db.now()))
                ids.append(cur.lastrowid)
    db.log("clips.find", {"asset": asset_id, "clips": ids})
    return ids
