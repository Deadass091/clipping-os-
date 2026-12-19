"""Platform-specific publishing packages. Every package carries the creator credit and waits for human approval."""
import json
import os
import re
import shutil
from collections import Counter

from . import db, rights
from . import config
from .config import LLM_MODEL, OUT

PLATFORMS = ("youtube", "tiktok", "instagram", "snapchat")
LIMITS = {"youtube": {"title": 100, "description": 5000},
          "tiktok": {"caption": 2200}, "instagram": {"caption": 2200}, "snapchat": {"caption": 160}}
NICHE_TAGS = {
    "business": ["business", "entrepreneur", "startup", "success"],
    "tech": ["tech", "ai", "technology", "innovation"],
    "podcast": ["podcast", "podcastclips", "interview"],
    "motivation": ["motivation", "mindset", "selfimprovement"],
    "education": ["learn", "education", "didyouknow"],
    "lifestyle": ["luxury", "lifestyle"],
}
STOP = set("the a an and or but so to of in on for with that this it is was are be i you we they he she "
           "my your our their me at as by from not just like have has had do did what when where how "
           "about there here can will would could should really very gonna know think".split())


def _keywords(text, n=4):
    toks = [t for t in re.findall(r"[a-z]{4,}", text.lower()) if t not in STOP]
    return [w for w, _ in Counter(toks).most_common(n)]


def template_copy(clip, creator, niche):
    BRAND_HANDLE = config.BRAND_HANDLE
    ch = config.channel()
    base = (clip["headline"] or clip["hook"]).strip().rstrip(".")
    kws = _keywords(clip["transcript"])
    tags = ch.get("hashtags") or NICHE_TAGS.get(niche or "podcast", NICHE_TAGS["podcast"])
    tags = list(dict.fromkeys(tags + kws[:2]))
    credit = f"Credit: {creator['name']}"
    copy = {
        "youtube": {"title": (base[:90] + " #Shorts"), "caption": "",
                    "description": f"{base}.\n\n{credit}" + (f" — full episode: {creator['url']}" if creator['url'] else "") + "\n"
                                   f"Clipped with permission by {BRAND_HANDLE}.",
                    "hashtags": ["#shorts"] + [f"#{t}" for t in tags[:3]], "cta": "Subscribe for daily clips"},
        "tiktok": {"title": "", "caption": f"{base} 👀 {credit}", "description": "",
                   "hashtags": [f"#{t}" for t in tags[:5]], "cta": "Follow for part 2"},
        "instagram": {"title": "", "caption": f"{base}\n\n🎙 {credit}\nFull episode link in bio.",
                      "description": "", "hashtags": [f"#{t}" for t in tags[:6]], "cta": "Save this for later"},
        "snapchat": {"title": "", "caption": f"{base[:120]} | {creator['name']}", "description": "",
                     "hashtags": [f"#{t}" for t in tags[:2]], "cta": ""},
    }
    for p, cta in ch.get("cta", {}).items():
        if p in copy:
            copy[p]["cta"] = cta
    return copy


def llm_copy(clip, creator, niche):
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return None
    import anthropic
    item = {"type": "object", "additionalProperties": False,
            "required": ["title", "caption", "description", "hashtags", "cta"],
            "properties": {k: {"type": "string"} for k in ("title", "caption", "description", "cta")}
            | {"hashtags": {"type": "array", "items": {"type": "string"}}}}
    schema = {"type": "object", "additionalProperties": False, "required": list(PLATFORMS),
              "properties": {p: item for p in PLATFORMS}}
    resp = anthropic.Anthropic().beta.messages.create(
        model=LLM_MODEL, max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
        system=(f"Channel: {config.channel().get('name', '')}. Voice: {config.channel().get('voice', '')} "
                "You write short-form video packaging. Tailor each platform: YouTube Shorts title "
                "<=90 chars with searchable keywords; TikTok caption conversational with 3-5 tags; "
                "Instagram caption with a line break, a save/share CTA and 5-8 tags; Snapchat caption "
                "<=120 chars, 1-2 tags. Never put words in the speaker's mouth: only quote text that "
                "appears in the transcript. No clickbait that misstates what happens. Always credit "
                "the creator by name."),
        messages=[{"role": "user", "content": json.dumps({
            "creator": creator["name"], "source_url": creator["url"], "niche": niche,
            "brand": config.BRAND_HANDLE, "headline": clip["headline"], "transcript": clip["transcript"]})}])
    if resp.stop_reason == "refusal":
        return None
    return json.loads(next(b.text for b in resp.content if b.type == "text"))


def _enforce(copy, creator):
    for p, d in copy.items():
        tags = " ".join(d["hashtags"])
        if creator["name"].lower() not in (d["caption"] + d["description"] + d["title"]).lower():
            if p == "youtube":
                d["description"] += f"\n\nCredit: {creator['name']}"
            else:
                d["caption"] += f" | Credit: {creator['name']}"
        lim = LIMITS[p]
        if "title" in lim:
            d["title"] = d["title"][:lim["title"]]
        if "caption" in lim:
            d["caption"] = d["caption"][:lim["caption"] - len(tags) - 1]
    return copy


def _apply_campaign(copy, camp):
    """Campaign rules: disclosure goes first, required hashtags are always present."""
    req = [t if t.startswith("#") else f"#{t}" for t in camp.get("hashtags", [])]
    disc = camp.get("disclosure", "")
    for p, d in copy.items():
        d["hashtags"] = req + [t for t in d["hashtags"] if t.lower() not in {r.lower() for r in req}]
        d["hashtags"] = d["hashtags"][:max(len(req), 6)]
        if disc:
            key = "description" if p == "youtube" else "caption"
            if not d[key].startswith(disc):
                d[key] = f"{disc} {d[key]}".strip()
            if p == "youtube" and d["title"] and not d["title"].startswith(disc):
                d["title"] = f"{disc} {d['title']}"
        if camp.get("link"):
            key = "description" if p == "youtube" else "caption"
            if camp["link"] not in d[key]:
                d[key] += f"\n{camp['link']}"
    return copy


def build(clip_id: int, use_llm=True) -> str:
    with db.connect() as c:
        clip = c.execute("SELECT * FROM clips WHERE id=?", (clip_id,)).fetchone()
        src = c.execute("""SELECT s.*, cr.name AS creator, cr.niche FROM assets a JOIN sources s ON s.id=a.source_id
                           JOIN creators cr ON cr.id=s.creator_id WHERE a.id=?""", (clip["asset_id"],)).fetchone()
    if clip["status"] not in ("rendered", "approved"):
        raise RuntimeError(f"Clip {clip_id} must be rendered first (status: {clip['status']}).")
    creator = {"name": src["creator"], "url": src["url"]}
    copy = (use_llm and llm_copy(clip, creator, src["niche"])) or template_copy(clip, creator, src["niche"])
    camp = config.campaign(src["campaign"]) if "campaign" in src.keys() else None
    if camp:
        copy = _apply_campaign(copy, camp)
    copy = _enforce(copy, creator)
    pkg_dir = OUT / f"clip_{clip_id}" / "package"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    manifest = {"channel": config.CHANNEL_ID or None, "monetised": config.channel().get("monetised", True),
                "channel_rules": config.channel().get("rules", []), "clip_id": clip_id, "video": "video.mp4", "cover": "cover.jpg",
                "creator": creator, "rights": {"type": src["rights_type"], "licence_ref": src["licence_ref"],
                                               "attribution": src["attribution"]},
                "transcript": clip["transcript"], "platforms": {},
                "campaign": ({k: camp.get(k) for k in ("slug", "name", "rules", "submit_within_minutes", "url")}
                             if camp else None)}
    shutil.copy2(clip["output_path"], pkg_dir / "video.mp4")
    shutil.copy2(clip["cover_path"], pkg_dir / "cover.jpg")
    platforms = config.channel().get("platforms", PLATFORMS)
    with db.connect() as c:
        for p in platforms:
            try:
                rights.check(src["id"], platform=p)
            except rights.RightsError as e:
                manifest["platforms"][p] = {"blocked": str(e)}
                continue
            d = copy[p]
            manifest["platforms"][p] = d
            c.execute("""INSERT INTO packages (clip_id, platform, title, caption, description, hashtags, cta, status)
                         VALUES (?,?,?,?,?,?,?, 'draft')
                         ON CONFLICT(clip_id, platform) DO UPDATE SET title=excluded.title, caption=excluded.caption,
                         description=excluded.description, hashtags=excluded.hashtags, cta=excluded.cta""",
                      (clip_id, p, d["title"], d["caption"], d["description"], " ".join(d["hashtags"]), d["cta"]))
    (pkg_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    lines = [f"# Upload package — clip {clip_id}", f"Creator: {creator['name']}  |  Source: {creator['url']}",
             f"Rights: {src['rights_type']} — {src['licence_ref']}", ""]
    if camp:
        lines += [f"**Campaign:** {camp.get('name', camp['slug'])} — submit the post link within "
                  f"{camp.get('submit_within_minutes', 30)} min of posting. One clip = one campaign.",
                  *[f"- {r}" for r in camp.get("rules", [])], ""]
    for p, d in manifest["platforms"].items():
        lines.append(f"## {p}")
        if "blocked" in d:
            lines.append(f"BLOCKED: {d['blocked']}\n")
            continue
        for k in ("title", "caption", "description", "cta"):
            if d.get(k):
                lines.append(f"**{k}:** {d[k]}")
        lines.append(f"**hashtags:** {' '.join(d['hashtags'])}\n")
    (pkg_dir / "UPLOAD.md").write_text("\n".join(lines), encoding="utf-8")
    db.log("package.build", {"clip": clip_id})
    return str(pkg_dir)
