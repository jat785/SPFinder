"""Private manual examples and per-picture review drafts for the local edition."""

import hashlib
import json
import time
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from PIL import Image
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from . import learning, pixai, small_models, sources, storage

router = APIRouter(prefix="/api")
MAX_BYTES = 100_000_000


class Download(BaseModel):
    model: Literal["instruct", "thinking"]
    network: Literal["direct", "proxy"]
    proxy_url: str = Field("", max_length=512)


@router.post("/learning/download")
def download(body: Download):
    try:
        proxy = storage.Config(network=body.network, proxy_url=body.proxy_url).proxy
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not small_models.start(body.model, proxy):
        raise HTTPException(409, "另一个模型正在下载，请稍后再试")
    return {"ok": True}


class Note(BaseModel):
    note: str = Field(max_length=2000)


class Edit(Note):
    stars: int = Field(ge=1, le=5, strict=True)
    previous: float


class Revision(BaseModel):
    previous: float


@router.post("/items/{item}/draft")
def save_draft(item: int, body: Note):
    with storage.db() as c:
        c.execute("BEGIN IMMEDIATE")
        if not c.execute(
            "SELECT 1 FROM pictures WHERE id=? AND status='pending' AND day IS NOT NULL",
            (item,),
        ).fetchone():
            raise HTTPException(409, "作品已处理，草稿未覆盖原决定")
        learning.draft(c, item, body.note)
    return {"ok": True}


def import_one(data, name, stars, note):
    if not data or len(data) > MAX_BYTES:
        raise HTTPException(400, "图片为空或超过 100 MB")
    if not 1 <= stars <= 5 or len(note) > 2000:
        raise HTTPException(400, "请给每张图片打 1–5 星，备注最多 2000 字")
    try:
        im = sources.preview_image(data)
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(400, "无法打开图片或尺寸过大") from exc
    digest = hashlib.md5(data).hexdigest()
    fp = sources.fingerprint(im)
    preview = pixai.jpeg(im)
    title = Path(name or "手动添加").name[:200]
    with storage.db() as c:
        c.execute("BEGIN IMMEDIATE")
        pending = c.execute(
            "SELECT 1 FROM pictures WHERE (fp=? OR digest=?) AND status IN ('pending','exporting')",
            (fp, digest),
        ).fetchone()
        if pending:
            raise HTTPException(409, "这张图正在待筛或导出，请在每日发现中处理")
        old = c.execute(
            "SELECT id FROM manual WHERE fp=? OR digest=?", (fp, digest)
        ).fetchone()
        if old:
            key = old[0]
            c.execute(
                "UPDATE manual SET stars=?,changed=?,error=NULL WHERE id=?",
                (stars, time.time(), key),
            )
        else:
            key = c.execute(
                "INSERT INTO manual(fp,digest,name,image,stars,changed) VALUES(?,?,?,?,?,?)",
                (fp, digest, title, preview, stars, time.time()),
            ).lastrowid
        learning.draft(c, -key, note)
        learning.activate(c, -key)
    learning.changed()
    return {"id": key, "updated": bool(old)}


@router.post("/training")
async def upload(request: Request):
    length = request.headers.get("content-length", "")
    if not length.isdigit() or int(length) > MAX_BYTES + 32768:
        raise HTTPException(413, "单张图片不能超过 100 MB")
    async with request.form(max_files=1, max_fields=2, max_part_size=16000) as form:
        photo = form.get("file")
        rating = form.get("stars")
        text = form.get("note", "")
        if (
            not isinstance(photo, UploadFile)
            or rating not in ("1", "2", "3", "4", "5")
            or not isinstance(text, str)
        ):
            raise HTTPException(400, "请选图并评分")
        data = await photo.read(MAX_BYTES + 1)
        return await run_in_threadpool(
            import_one, data, photo.filename, int(rating), text
        )


@router.get("/training")
def training(offset: int = 0):
    with storage.db() as c:
        rows = c.execute(
            """SELECT m.id,m.name,m.stars,m.changed,m.error,m.vector IS NOT NULL AS encoded,
                 o.note,o.state,o.answer,o.error AS ai_error FROM manual m
                 LEFT JOIN opinion o ON o.item=-m.id ORDER BY m.changed DESC,m.id DESC LIMIT 48 OFFSET ?""",
            (max(0, offset),),
        )
        return [
            dict(row, answer=json.loads(row["answer"]) if row["answer"] else None)
            for row in rows
        ]


@router.get("/training/{item}/image")
def photo(item: int):
    with storage.db() as c:
        r = c.execute("SELECT image FROM manual WHERE id=?", (item,)).fetchone()
    if not r:
        raise HTTPException(404, "已移除")
    return Response(content=r[0], media_type="image/jpeg")


@router.post("/training/{item}/edit")
def edit(item: int, body: Edit):
    with storage.db() as c:
        if not c.execute(
            "UPDATE manual SET stars=?,changed=?,error=NULL WHERE id=? AND changed=?",
            (body.stars, time.time(), item, body.previous),
        ).rowcount:
            raise HTTPException(409, "训练记录已变化，请刷新重试")
        learning.draft(c, -item, body.note)
        learning.activate(c, -item)
    learning.changed()
    return {"ok": True}


@router.post("/training/{item}/remove")
def remove(item: int, body: Revision):
    with storage.db() as c:
        if not c.execute(
            "DELETE FROM manual WHERE id=? AND changed=?", (item, body.previous)
        ).rowcount:
            raise HTTPException(409, "训练记录已变化，请刷新重试")
    learning.changed()
    return {"ok": True}


@router.post("/learning/retry")
def retry():
    with storage.db() as c:
        c.execute(
            "UPDATE opinion SET state='queued',retry=0,attempts=0,error=NULL WHERE state='error' OR (state='queued' AND retry>0)"
        )
        c.execute("UPDATE manual SET error=NULL WHERE vector IS NULL")
        for row in c.execute(
            "SELECT item FROM opinion WHERE state='missing'"
        ).fetchall():
            if learning.valid(c, row["item"]):
                learning.activate(c, row["item"])
    learning.changed()
    return {"ok": True}


class Correction(Note):
    version: str = Field(min_length=32, max_length=32)


@router.post("/items/{item}/note")
def correct(item: int, body: Correction):
    """Edit a committed note without repeating export or changing review totals."""
    with storage.db() as c:
        c.execute("BEGIN IMMEDIATE")
        prior = c.execute(
            "SELECT image FROM opinion WHERE item=? AND version=? AND state!='draft'",
            (item, body.version),
        ).fetchone()
        if item <= 0 or not prior or not learning.valid(c, item):
            raise HTTPException(409, "记录已变化，请刷新后再试")
        learning.draft(c, item, body.note)
        if body.note.strip():
            learning.activate(c, item, prior["image"])
    learning.changed()
    return {"ok": True}


@router.get("/learning/notes")
def recent():
    with storage.db() as c:
        rows = c.execute("""SELECT o.item,o.note,o.state,o.answer,o.error,o.version,
           CASE WHEN item<0 THEN 'manual' ELSE p.status END status,COALESCE(m.stars,p.stars) stars,
           COALESCE(m.name,p.site) title FROM opinion o LEFT JOIN pictures p ON p.id=o.item
           LEFT JOIN manual m ON -m.id=o.item WHERE o.state!='draft' ORDER BY o.changed DESC, o.item LIMIT 100""")
        return [
            dict(r, answer=json.loads(r["answer"]) if r["answer"] else None)
            for r in rows
        ]
