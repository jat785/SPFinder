"""Versioned feedback queue, local preference memory and tag-based explanations."""

import json
import logging
import secrets
import threading
import time
from pathlib import Path

import numpy as np

from . import annotations, note_models, personal, pixai, qwen, storage

wake = threading.Event()
log = logging.getLogger(__name__)
activity = "就绪"


def draft(c, key, note):
    if not note.strip():
        c.execute("DELETE FROM opinion WHERE item=?", (key,))
    else:
        c.execute(
            "REPLACE INTO opinion(item,note,version,state) VALUES (?,?,?,'draft')",
            (key, note.strip(), secrets.token_hex(16)),
        )


def cancel(c, key):
    if storage.V2:
        c.execute(
            "UPDATE opinion SET state='draft',version=?,image=NULL,answer=NULL,error=NULL,attempts=0,retry=0 WHERE item=?",
            (secrets.token_hex(16), key),
        )


def activate(c, key, previous_image=None):
    if not storage.V2:
        return
    row = c.execute("SELECT image FROM opinion WHERE item=?", (key,)).fetchone()
    if not row:
        return
    image = previous_image or row["image"]
    if key > 0 and not image:
        picture = c.execute(
            "SELECT id,thumb,exported,original,site FROM pictures WHERE id=?", (key,)
        ).fetchone()
        try:
            image = pixai.source(picture, storage.config().preview_dir)
        except (OSError, ValueError):
            pass
    state = "queued" if key < 0 or image else "missing"
    c.execute(
        "UPDATE opinion SET state=?,image=?,version=?,answer=NULL,error=NULL,attempts=0,retry=0,changed=? WHERE item=?",
        (state, image, secrets.token_hex(16), time.time(), key),
    )


def changed():
    if storage.V2:
        wake.set()


def valid(c, key):
    if key < 0:
        return c.execute(
            "SELECT 'manual' status,stars,image FROM manual WHERE id=?", (-key,)
        ).fetchone()
    return c.execute(
        "SELECT status,stars,NULL image FROM pictures WHERE id=? AND status IN ('kept','feedback','rejected')",
        (key,),
    ).fetchone()


def queued(c):
    return c.execute(
        """
       SELECT o.item,o.version FROM opinion o
       WHERE state='queued' AND retry<=? AND (
        EXISTS(SELECT 1 FROM pictures p WHERE p.id=o.item AND p.status IN ('kept','feedback','rejected'))
        OR EXISTS(SELECT 1 FROM manual m WHERE m.id=-o.item AND m.vector IS NOT NULL))
       ORDER BY attempts,item LIMIT 24""",
        (time.time(),),
    ).fetchall()


def fail(job):
    with storage.db() as c:
        c.execute(
            """UPDATE opinion SET error='分析暂未完成，可重试',attempts=attempts+1,
                   retry=?,state=CASE WHEN attempts>=2 THEN 'error' ELSE 'queued' END
                   WHERE item=? AND version=? AND state='queued'""",
            (time.time() + 120, job["item"], job["version"]),
        )


def analyze(ask, job):
    key, version = job["item"], job["version"]
    with storage.db() as c:
        item = valid(c, key)
        row = c.execute(
            "SELECT note,image FROM opinion WHERE item=? AND version=? AND state='queued'",
            (key, version),
        ).fetchone()
        if not item or not row:
            return
        vocab = annotations.proposed(c, key)
    answer = annotations.extract(
        ask,
        item["image"] or row["image"],
        item["status"],
        item["stars"],
        row["note"],
        vocab,
    )
    with storage.db() as c:
        if valid(c, key):
            c.execute(
                "UPDATE opinion SET state='done',answer=?,error=NULL WHERE item=? AND version=? AND state='queued'",
                (json.dumps(answer, ensure_ascii=False), key, version),
            )


def switch_model(model):
    # Keep completed preferences and all pending notes across a model switch.
    with storage.db() as c:
        c.execute("""UPDATE opinion SET state='queued',attempts=0,retry=0,error=NULL,
                     version=lower(hex(randomblob(16))) WHERE state IN ('error','queued')""")
    if model != "qwen4":
        qwen.shutdown()
    changed()


def process(stop):
    global activity
    cfg = storage.config()
    if cfg.note_model == "off":
        return

    def cancelled():
        return stop.is_set() or storage.config().note_model != cfg.note_model

    with storage.db() as c:
        jobs = queued(c)
    if not jobs or cancelled():
        return
    activity = "正在分析偏好备注"
    try:
        with pixai.device_lock, note_models.session(cfg, stop) as ask:
            # A cold start can take over a minute. Include new decisions in this session.
            for _ in range(4):
                with storage.db() as c:
                    jobs = queued(c)
                if not jobs or cancelled():
                    return
                for job in jobs:
                    if cancelled():
                        return
                    try:
                        analyze(ask, job)
                    except Exception as exc:
                        if cancelled():
                            return
                        if isinstance(
                            exc, (BrokenPipeError, TimeoutError, ChildProcessError)
                        ):
                            raise
                        log.warning("备注分析失败 %s", type(exc).__name__)
                        fail(job)
    except Exception as exc:  # noqa: BLE001 - isolate failures in model jobs
        if not cancelled():
            log.warning("本地图文模型暂不可用 %s", type(exc).__name__)
            for job in jobs:
                fail(job)


def encode_feedback(cfg, stop):
    # encode() exits before loading the model if the corresponding queue is empty.
    def report(_message):
        global activity
        activity = "PixAI 正在提取训练特征"

    try:
        pixai.encode(cfg, report, "manual", stop)
    except Exception:
        with storage.db() as c:
            c.execute("UPDATE manual SET error='提取失败，请重试' WHERE vector IS NULL")
        raise
    if not stop.is_set():
        pixai.encode(cfg, report, "decided", stop)


def worker(stop):
    global activity
    dirty = True
    while not stop.is_set():
        if wake.is_set():
            wake.clear()
            dirty = True
        try:
            # Timed wakeups retry queued analyses. Only feedback changes require refitting.
            if dirty:
                personal.refit()
            encode_feedback(storage.config(), stop)
            process(stop)
            activity = "就绪"
            dirty = False
        except Exception as exc:  # noqa: BLE001 - isolate failures in model jobs
            log.warning("个人模型更新暂停 %s", type(exc).__name__)
            activity = "学习暂缓，请检查本地模型"
            dirty = True
        wake.wait(20)


def summary(c):
    row = c.execute("SELECT summary,updated FROM personal_fit WHERE id=1").fetchone()
    data = (
        json.loads(row[0])
        if row
        else {"count": 0, "positive": 0, "negative": 0, "neutral": 0}
    )
    data.update(updated=row[1] if row else 0, activity=activity, qwen=qwen.activity)
    data.update(
        dict(
            c.execute("""SELECT
        (SELECT count(*) FROM missing_picture) AS missing,
        (SELECT count(*) FROM manual) AS manual,
        (SELECT count(*) FROM manual WHERE vector IS NULL AND error IS NULL) AS encoding,
        (SELECT count(*) FROM opinion WHERE state='queued') AS queued,
        (SELECT count(*) FROM opinion WHERE state='done') AS analyzed,
        (SELECT count(*) FROM opinion WHERE state IN ('error','missing'))+
        (SELECT count(*) FROM manual WHERE error IS NOT NULL) AS failed""").fetchone()
        )
    )
    return data


def refine(rows, scores, clues, preview, stop):
    """Recheck an initial shortlist against visual details that may not have a tag."""
    cfg = storage.config()
    if cfg.note_model == "off":
        return scores
    prompt = annotations.shortlist_prompt(clues)
    if not prompt or stop.is_set():
        return scores
    priority = np.argsort(-scores, kind="stable")[:24]
    adjusted = scores.copy()
    try:
        with pixai.device_lock, note_models.session(cfg, stop) as ask:
            for i in range(0, len(priority), 4):
                if stop.is_set():
                    return scores
                group = priority[i : i + 4]
                images = []
                for j in group:
                    thumb = rows[j]["thumb"]
                    if Path(thumb).name != thumb or (preview / thumb).is_symlink():
                        raise ValueError("预览路径无效")
                    images.append((preview / thumb).read_bytes())
                keys = [f"image_{j + 1}" for j in range(len(images))]
                result = ask(images, prompt, keys)
                for j, key in zip(group, keys, strict=True):
                    adjusted[j] += {"-1": -0.35, "1": 0.35, "0": 0}.get(
                        result[key].strip(), 0
                    )
        return adjusted
    except Exception as exc:  # noqa: BLE001 - isolate failures in model jobs
        log.warning("图文复核暂不可用，沿用个人排序 %s", type(exc).__name__)
        return scores
