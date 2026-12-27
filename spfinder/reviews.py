"""Transactional changes to ratings, drafts and review decisions."""

import time
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field

from . import learning, storage


class Action(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=300)
    action: Literal[
        "kept", "rejected", "feedback", "deleted", "skipped", "undo", "rate", "retry"
    ]
    stars: int = Field(0, ge=0, le=5)
    notes: dict[int, str] = Field(default_factory=dict, max_length=300)


class RatingEdit(BaseModel):
    status: Literal["kept", "rejected", "feedback"]
    previous: int = Field(ge=0, le=5, strict=True)
    stars: int = Field(ge=1, le=5, strict=True)
    modified: float


def apply_drafts(c, action):
    if not storage.V2 or not action.notes:
        return
    if any(len(note) > 2000 for note in action.notes.values()):
        raise HTTPException(400, "单张备注不可超过 2000 字")
    ids = action.notes.keys() & set(action.ids)
    if ids:
        slots = ",".join("?" for _ in ids)
        pending = c.execute(
            f"SELECT id FROM pictures WHERE id IN ({slots}) AND status='pending' AND day IS NOT NULL",
            list(ids),
        ).fetchall()
        for (item,) in pending:
            learning.draft(c, item, action.notes[item])


def queue_exports(c, action):
    """Snapshot the export destination before handing work to the export thread."""
    settings = storage.config().model_dump_json()
    apply_drafts(c, action)
    accepted = []
    for item in dict.fromkeys(action.ids):
        changed = c.execute(
            "UPDATE pictures SET status='exporting',error=NULL WHERE id=? "
            "AND status='pending' AND day IS NOT NULL AND (? OR error IS NOT NULL)",
            (item, action.action == "kept"),
        ).rowcount
        if changed:
            c.execute(
                "INSERT INTO export_queue(picture,settings) VALUES(?,?)",
                (item, settings),
            )
            accepted.append(item)
    return accepted


def rerate(c, item, edit):
    # Do not refresh the undo deadline or change the original decision/export.
    changed = c.execute(
        "UPDATE pictures SET stars=? WHERE id=? AND day IS NOT NULL AND vector IS NOT NULL "
        "AND status=? AND stars=? AND modified=?",
        (edit.stars, item, edit.status, edit.previous, edit.modified),
    ).rowcount
    if not changed:
        raise HTTPException(409, "记录已变化或没有可学习的特征，请刷新后再试")
    learning.activate(c, item)


def decide(c, action):
    """Rate or finalize pending pictures in a single transaction."""
    ids = list(dict.fromkeys(action.ids))
    placeholders = ",".join("?" for _ in ids)
    pending = f"id IN ({placeholders}) AND day IS NOT NULL AND status='pending'"
    if action.action == "rate":
        changed = c.execute(
            f"UPDATE pictures SET stars=? WHERE {pending}", (action.stars, *ids)
        ).rowcount
        if changed != len(ids):
            raise HTTPException(409, "只能给待筛作品评分，请先撤销决定")
        return

    clear = action.action in ("deleted", "skipped")
    if action.action == "feedback":
        missing = c.execute(
            f"SELECT count(*) FROM pictures WHERE {pending} AND stars=0", ids
        ).fetchone()[0]
        if missing:
            raise HTTPException(409, f"还有 {missing} 张未评分，请先打星。本次未提交。")
    if not clear:
        apply_drafts(c, action)
    reset = ",stars=0,vector=NULL" if clear else ""
    accepted = c.execute(
        f"UPDATE pictures SET status=?,modified=?,error=NULL{reset} WHERE {pending} RETURNING id",
        (action.action, time.time(), *ids),
    ).fetchall()
    if not storage.V2:
        return
    if clear:
        c.executemany("DELETE FROM missing_picture WHERE item=?", accepted)
    elif accepted:
        # Most reviews have no note. Only resolve image data for actual drafts.
        slots = ",".join("?" for _ in accepted)
        annotated = c.execute(
            f"SELECT item FROM opinion WHERE item IN ({slots})",
            [row[0] for row in accepted],
        ).fetchall()
        for (item,) in annotated:
            learning.activate(c, item)
