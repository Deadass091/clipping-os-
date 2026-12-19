"""Rights gate. Nothing is ingested, rendered or published unless its source passes here."""
from datetime import datetime, timezone

from . import db


class RightsError(Exception):
    pass


def add_creator(name, channel_url=None, contact=None, niche=None, notes=None) -> int:
    with db.connect() as c:
        cur = c.execute(
            "INSERT INTO creators (name, channel_url, contact, niche, notes, created_at) VALUES (?,?,?,?,?,?)",
            (name, channel_url, contact, niche, notes, db.now()))
        cid = cur.lastrowid
    db.log("creator.add", {"id": cid, "name": name})
    return cid


def add_source(creator_id, title, url=None) -> int:
    with db.connect() as c:
        cur = c.execute(
            "INSERT INTO sources (creator_id, title, url, created_at) VALUES (?,?,?,?)",
            (creator_id, title, url, db.now()))
        sid = cur.lastrowid
    db.log("source.add", {"id": sid, "title": title, "url": url})
    return sid


def approve_source(source_id, rights_type, licence_ref=None, evidence_path=None,
                   commercial=True, platforms="youtube,tiktok,instagram,snapchat",
                   attribution=None, approved_by="owner", expires_at=None):
    if not (licence_ref or evidence_path):
        raise RightsError("Approval needs proof: a licence reference or an evidence file.")
    if not attribution:
        raise RightsError("Approval needs an attribution/credit line for the original creator.")
    with db.connect() as c:
        c.execute("""UPDATE sources SET rights_status='approved', rights_type=?, licence_ref=?,
                     evidence_path=?, commercial_allowed=?, platforms_allowed=?, attribution=?,
                     approved_by=?, approved_at=?, expires_at=? WHERE id=?""",
                  (rights_type, licence_ref, evidence_path, int(commercial), platforms,
                   attribution, approved_by, db.now(), expires_at, source_id))
    db.log("source.approve", {"id": source_id, "rights_type": rights_type}, actor=approved_by)


def set_status(source_id, status, actor="owner"):
    with db.connect() as c:
        c.execute("UPDATE sources SET rights_status=? WHERE id=?", (status, source_id))
    db.log(f"source.{status}", {"id": source_id}, actor=actor)


def check(source_id, platform=None, commercial=True) -> dict:
    """Raise RightsError unless the source may be used (optionally on a given platform)."""
    with db.connect() as c:
        row = c.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
    if row is None:
        raise RightsError(f"Source {source_id} does not exist.")
    if row["rights_status"] != "approved":
        raise RightsError(f"Source {source_id} rights status is '{row['rights_status']}', not approved.")
    if not (row["licence_ref"] or row["evidence_path"]):
        raise RightsError(f"Source {source_id} has no recorded licence or evidence.")
    if commercial and not row["commercial_allowed"]:
        raise RightsError(f"Source {source_id} is not cleared for commercial use.")
    if row["expires_at"]:
        exp = datetime.fromisoformat(row["expires_at"])
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if exp < datetime.now(timezone.utc):
            raise RightsError(f"Source {source_id} permission expired on {row['expires_at']}.")
    if platform and platform not in row["platforms_allowed"].split(","):
        raise RightsError(f"Source {source_id} is not cleared for {platform}.")
    return dict(row)
