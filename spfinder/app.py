import json
import logging
import threading
import time
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlparse

import requests
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import (
    assets,
    connections,
    learning,
    note_models,
    personal,
    pixai,
    pixiv_auth,
    qwen,
    reviews,
    small_models,
    sources,
    storage,
)
from .insights import summarize
from .ranking import learning_samples, publish
from .reviews import Action, RatingEdit
from .sources import collect, export, rebuild_preview
from .storage import ROOT, Config, config, db, get, init, put
from .vision import create_session, embed, encode, read_pixels

logger = logging.getLogger(__name__)
lock = threading.Lock()
download_state = {"active": False, "received": 0, "error": ""}
review_lock = threading.Lock()
stop = threading.Event()
export_ready = threading.Event()
UNDO_SECONDS = 24 * 60 * 60


DECIDED = ("rejected", "skipped", "kept", "feedback", "deleted")


def preview_path(name, preview=None):
    preview = preview or config().preview_dir
    if (
        not name
        or Path(name).name != name
        or not name.endswith(".jpg")
        or preview.is_symlink()
        or (preview / name).is_symlink()
    ):
        raise ValueError("预览路径无效")
    return preview / name


def discard_preview(name, preview=None):
    try:
        preview_path(name, preview).unlink(missing_ok=True)
        return True
    except (OSError, ValueError):
        logger.warning("无法清理预览 %r", name, exc_info=True)
        return False


def cleanup():
    cutoff = time.time() - UNDO_SECONDS
    with db() as c:
        c.execute(
            "UPDATE pictures SET vector=NULL,stars=0 WHERE status IN ('deleted','skipped') "
            "AND (vector IS NOT NULL OR stars!=0)"
        )
        preview = config().preview_dir
        cached = {p.name for p in preview.glob("*.jpg")}
        for r in c.execute(
            "SELECT thumb FROM pictures WHERE status IN (?,?,?,?,?) AND error IS NULL AND modified<=?",
            (*DECIDED, cutoff),
        ):
            if r["thumb"] in cached:
                discard_preview(r["thumb"], preview)


def run(cfg, automatic):
    def report(msg):
        put("progress", msg)

    try:
        cfg.validate_paths()
        storage.prepare_cache(cfg)
        with review_lock:
            cleanup()
        report("正在索引本地图片并准备候选")
        settings = cfg.model_dump()
        if not automatic or get("awaiting_encoder") != settings:
            put("notes", [])
            put("failed_sites", [])
            notes, failed_sites = collect(cfg, report)
            put("failed_sites", failed_sites)
            put("notes", notes)
            put("awaiting_encoder", settings)
        if storage.V2:
            pixai.encode(cfg, report, stop=stop)
            if stop.is_set():
                return
        else:
            encode(cfg, report)
        put("awaiting_encoder", None)
        n = publish(cfg, stop=stop) if storage.V2 else publish(cfg)
        remaining = storage.awaiting_count()
        failed = get("failed_sites", [])
        if failed and not n:
            put("retry", time.time() + 3600)
            report(
                "联网采集失败 · 本次未新增推荐，请展开查看详情"
                + ("，1 小时后重试" if automatic else "")
            )
            return
        result = "部分来源采集失败" if failed else "完成"
        report(
            f"{result} · 新增推荐 {n} 张"
            + (f"，剩余 {remaining} 张待编码，下次续跑" if remaining else "")
        )
        put("last_day", date.today().isoformat())
        put("retry", 0)
    except Exception as exc:  # noqa: BLE001 - report background job failure
        put("retry", time.time() + 3600)
        report("任务失败 · " + str(exc)[:500])
    finally:
        lock.release()


def model_ready(cfg):
    if storage.V2:
        return pixai.installed()
    return assets.installed(cfg.model_file)


def start(cfg, automatic=False):
    if not lock.acquire(blocking=False):
        return False
    if cfg != config() or not model_ready(cfg):
        lock.release()
        return False
    threading.Thread(target=run, args=(cfg, automatic), daemon=False).start()
    return True


def schedule():
    next_cleanup = time.monotonic() + 60
    while not stop.wait(15):
        if time.monotonic() >= next_cleanup:
            with review_lock:
                cleanup()
            next_cleanup = time.monotonic() + 60
        cfg = config()
        now = datetime.now()
        if (
            cfg.daily
            and now.strftime("%H:%M") >= cfg.at
            and get("last_day") != now.date().isoformat()
            and time.time() >= get("retry", 0)
        ):
            start(cfg, True)


def export_next():
    # Only this worker consumes jobs. No review lock or open transaction while
    # validating paths, downloading an original or waiting for the NAS.
    with db() as c:
        row = c.execute(
            "SELECT q.job,q.settings,p.* FROM export_queue q JOIN pictures p "
            "ON p.id=q.picture ORDER BY q.job LIMIT 1"
        ).fetchone()
    if not row:
        return False
    job = row["job"]

    def cancelled():
        with db() as c:
            return not c.execute(
                "SELECT 1 FROM export_queue WHERE job=?", (job,)
            ).fetchone()

    exported = row["exported"]
    error = None
    if not exported:
        try:
            cfg = Config.from_saved(json.loads(row["settings"]))
            cfg.validate_paths()
            exported = export(
                row, Path(cfg.output), cancelled=cancelled, proxy=cfg.proxy
            )
        except Exception as exc:  # noqa: BLE001 - make this item retryable, continue the batch
            error = (
                sources.network_error(exc)
                if isinstance(exc, requests.RequestException)
                else str(exc)[:220] or type(exc).__name__
            )

    with review_lock, db() as c:
        active = c.execute("DELETE FROM export_queue WHERE job=?", (job,)).rowcount
        if active:
            c.execute(
                "UPDATE pictures SET status=?,modified=?,exported=?,error=? "
                "WHERE id=? AND status='exporting'",
                (
                    "pending" if error else "kept",
                    time.time(),
                    exported,
                    error,
                    row["id"],
                ),
            )
            if not error:
                learning.activate(c, row["id"])
        elif exported:
            # Undo raced with an already-started write. Remember the file,
            # never remove it or overwrite a newer decision or rating.
            c.execute(
                "UPDATE pictures SET exported=? WHERE id=?", (exported, row["id"])
            )
    if active and not error:
        learning.changed()
    return True


def export_worker():
    while not stop.is_set():
        export_ready.clear()
        try:
            if not export_next():
                export_ready.wait(10)
        except Exception:
            logger.exception("后台导出队列暂时不可用，稍后重试")
            stop.wait(2)


@asynccontextmanager
async def lifespan(app):
    init()
    cleanup()
    stop.clear()
    timer = threading.Thread(target=schedule, daemon=True)
    worker = threading.Thread(target=export_worker, daemon=True)
    if storage.V2:
        learner = threading.Thread(target=learning.worker, args=(stop,), daemon=True)
        learner.start()
    timer.start()
    worker.start()
    try:
        yield
    finally:
        stop.set()
        export_ready.set()
        if storage.V2:
            learning.wake.set()
            qwen.shutdown()
            learner.join(timeout=25)
        timer.join()
        worker.join(timeout=5)


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)
app.add_middleware(
    TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"]
)


@app.middleware("http")
async def local(request: Request, call_next):
    origin = request.headers.get("origin")
    if (origin and urlparse(origin).netloc != request.headers.get("host")) or (
        request.method == "POST" and request.headers.get("x-spfinder") != "1"
    ):
        return JSONResponse({"detail": "请从本地界面操作"}, status_code=403)
    response = await call_next(request)
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/state")
def state():
    with db() as c:
        model_state = learning.summary(c) if storage.V2 else None
        counts = {}
        total = errors = 0
        for status, n, encoded, failed in c.execute(
            "SELECT status,count(*),sum(vector IS NOT NULL),sum(error IS NOT NULL) FROM pictures GROUP BY status"
        ):
            counts[status] = n
            total += encoded
            errors += failed
        days = [
            dict(r)
            for r in c.execute(
                "SELECT day,count(*) total,sum(status='pending') pending, sum(status='kept') kept FROM pictures WHERE day IS NOT NULL GROUP BY day ORDER BY day DESC"
            )
        ]
        meta = {
            k: json.loads(v)
            for k, v in c.execute(
                "SELECT k,val FROM meta WHERE k IN ('progress','notes','failed_sites')"
            )
        }
    cfg = config()
    return {
        "counts": counts,
        "days": days,
        "errors": errors,
        "encoded": total,
        "model": model_ready(cfg),
        "personal": model_state,
        "note_download": small_models.status() if storage.V2 else None,
        "download": {**download_state, "total": assets.SIZE},
        "storage": {
            "mode": storage.MODE,
            "config": str(storage.CONFIG),
            "data": str(storage.DATA),
            "database": str(storage.DATA / "index.db"),
        },
        "config": cfg,
        "today": date.today().isoformat(),
        "busy": lock.locked(),
        "progress": meta.get("progress", "等待首次运行"),
        "notes": meta.get("notes", []),
        "failed_sites": meta.get("failed_sites", []),
        "configured": storage.CONFIG.is_file(),
    }


@app.get("/api/profile")
def profile():
    with db() as c:
        sites = c.execute(
            "SELECT site,count(*) n,sum(status='kept') kept FROM pictures "
            "WHERE day IS NOT NULL AND status IN (?,?,?,?,?) GROUP BY site",
            DECIDED,
        ).fetchall()
        tags = storage.kept_tags(c)
        if storage.V2:
            candidates = []
            data = personal.samples(c)
            samples = (
                [
                    r
                    for r in data
                    if r["status"] in ("seed", "kept")
                    or r["status"] == "manual"
                    and r["stars"] >= 4
                ],
                [
                    r
                    for r in data
                    if r["status"] == "rejected"
                    or r["status"] == "manual"
                    and r["stars"] <= 2
                ],
                [r for r in data if r["status"] == "feedback"],
            )
        else:
            samples = learning_samples(c)
            candidates = c.execute(
                "SELECT vector,tags FROM pictures WHERE status='pool' AND vector IS NOT NULL "
                "AND tags!='' ORDER BY id DESC LIMIT 256"
            ).fetchall()
    insights, evidence = summarize(*samples, candidates)
    return {
        "insights": insights,
        "evidence": evidence,
        "reviewed": sum(s["n"] for s in sites),
        "kept": sum(s["kept"] for s in sites),
        "sites": [dict(s) for s in sites],
        "tags": [t + " × " + str(n) for t, n in tags.most_common(14)],
    }


def download_model(cfg):
    def report(received):
        if stop.is_set():
            raise InterruptedError
        download_state["received"] = received

    try:
        assets.download(cfg, report)
    except requests.RequestException as exc:
        download_state["error"] = sources.network_error(exc)
    except assets.ModelError as exc:
        download_state["error"] = str(exc)
    except (OSError, ValueError):
        # Do not forward redirect URLs, proxy diagnostics or signed parameters.
        download_state["error"] = (
            "下载失败，请检查网络、代理、目录权限和可用空间，再重试。"
        )
    finally:
        download_state["active"] = False
        lock.release()


@app.get("/api/pixiv/status")
def pixiv_status():
    return connections.pixiv_status()


class AuthStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    force: bool = False


class AuthCode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(max_length=4096)


@app.get("/api/pixiv/auth")
def pixiv_auth_state():
    return pixiv_auth.state()


def pixiv_auth_busy():
    return {
        "ok": False,
        "status": "busy",
        "category": "busy",
        "message": "推荐任务运行中，请等待任务结束后再授权。",
    }


@app.post("/api/pixiv/auth/start")
def pixiv_auth_start(body: AuthStart | None = None):
    if lock.locked():
        return pixiv_auth_busy()
    return pixiv_auth.start(force=bool(body and body.force))


@app.post("/api/pixiv/auth/complete")
def pixiv_auth_complete(body: AuthCode):
    if lock.locked():
        return pixiv_auth_busy()
    result = pixiv_auth.complete(body.code)
    if result.get("status") == "success":
        result["local"] = connections.pixiv_status()
    return result


@app.post("/api/pixiv/auth/cancel")
def pixiv_auth_cancel():
    return pixiv_auth.cancel()


@app.post("/api/connection")
def connection(body: connections.Probe):
    return connections.probe(body)


@app.post("/api/config")
def configure(cfg: Config, download: bool = False):
    if not lock.acquire(blocking=False):
        raise HTTPException(409, "任务进行中，请稍后再修改设置")
    started = False
    try:
        switch = storage.V2 and cfg.note_model != config().note_model
        if switch:
            note_models.validate(cfg.note_model)
        if storage.V2:
            if download:
                raise ValueError("本地版使用已安装的 PixAI")
            cfg.model_dir = str(storage.MODELS)
            oldcache = storage.xdg("XDG_CACHE_HOME", ".cache").resolve()
            cache = Path(cfg.cache_dir).resolve()
            if cache.is_relative_to(oldcache) or not cache.is_relative_to(
                storage.DATA.resolve()
            ):
                raise ValueError("新版缓存必须保存在独立的新版数据目录中")
        with review_lock:
            if "Pixiv" in cfg.sites:
                status = connections.pixiv_status()
                if not status["ready"]:
                    raise ValueError(
                        status["message"] + "请查看「授权来源」或取消勾选 Pixiv。"
                    )
            assets.apply_config(cfg)
        if switch:
            learning.switch_model(cfg.note_model)
        download_state.update(active=False, received=0, error="")
        if download and not model_ready(cfg):
            download_state["active"] = True
            threading.Thread(target=download_model, args=(cfg,), daemon=False).start()
            started = True
        return {"ok": True, "downloading": started}
    except (ValueError, OSError, RuntimeError) as exc:
        raise HTTPException(400, f"设置未保存：{exc}") from exc
    finally:
        if not started:
            download_state["active"] = False
            lock.release()


@app.post("/api/run")
def manual():
    cfg = config()
    if not model_ready(cfg):
        raise HTTPException(
            409,
            "请检查 PixAI 模型和运行环境"
            if storage.V2
            else "请先在设置中选择模型目录并下载或导入模型",
        )
    if not start(cfg):
        raise HTTPException(409, "已有任务运行中，请稍后再试")
    return {"ok": True}


@app.get("/api/items")
def items(day: str = "", status: str = "pending", offset: int = 0):
    where = "day IS NOT NULL"
    args = []
    if status == "error":
        where += " AND error IS NOT NULL"
    elif status == "deleted":
        where += " AND status IN ('deleted','skipped')"
    elif status != "all":
        where += " AND status=?"
        args.append(status)
    if day:
        where += " AND day=?"
        args.append(day)
    with db() as c:
        rows = c.execute(
            "SELECT id,src,site,artist,day,reason,status,stars,error,thumb,modified,exported FROM pictures WHERE "
            + where
            + " ORDER BY day DESC,score DESC,id LIMIT 300 OFFSET ?",
            args + [offset],
        ).fetchall()
        comments = {}
        if storage.V2 and rows:
            keys = [r["id"] for r in rows]
            placeholders = ",".join("?" for _ in keys)
            comments = {
                r["item"]: r
                for r in c.execute(
                    f"SELECT item,note,state FROM opinion WHERE item IN ({placeholders})",
                    keys,
                )
            }
    preview = config().preview_dir
    return [
        dict(
            r,
            available=preview_path(r["thumb"], preview).is_file(),
            note=comments[r["id"]]["note"] if r["id"] in comments else "",
            analysis=comments[r["id"]]["state"] if r["id"] in comments else None,
        )
        for r in rows
    ]


@app.get("/api/image/{item}")
def image(item: int):
    with db() as c:
        r = c.execute(
            "SELECT thumb FROM pictures WHERE id=? AND day IS NOT NULL", (item,)
        ).fetchone()
    path = preview_path(r[0]) if r else None
    if not path or not path.is_file():
        raise HTTPException(404, "预览已清理")
    return FileResponse(path)


def undo_review(row, session):
    path = preview_path(row["thumb"])
    created = False
    try:
        if not path.is_file():
            image = rebuild_preview(row, proxy=config().proxy)
            with path.open("xb") as f:
                created = True
                image.save(f, format="JPEG", quality=89)
        vector = row["vector"]
        if vector is None and not storage.V2:
            # Deleted items have no features. Rebuild only on explicit undo.
            if session is None:
                session = create_session("cpu")
            vector = embed(session, [read_pixels(path)])[0]
        with db() as c:
            c.execute(
                "UPDATE pictures SET status='pending',error=NULL,modified=0,vector=? WHERE id=?",
                (vector, row["id"]),
            )
            if storage.V2:
                learning.cancel(c, row["id"])
                c.execute("DELETE FROM missing_picture WHERE item=?", (row["id"],))
        return session
    except Exception:
        if created:
            discard_preview(row["thumb"])
        raise


@app.post("/api/items/{item}/rating")
def rerate(item: int, edit: RatingEdit):
    with review_lock, db() as c:
        reviews.rerate(c, item, edit)
    learning.changed()
    return {"stars": edit.stars}


@app.post("/api/review")
def review(action: Action):
    with review_lock:
        if action.action == "undo":
            return undo_batch(action.ids)
        if action.action in ("kept", "retry"):
            with db() as c:
                accepted = reviews.queue_exports(c, action)
            export_ready.set()
            return {"errors": [], "queued": accepted}
        with db() as c:
            reviews.decide(c, action)
        if action.action != "rate":
            learning.changed()
        return {"errors": []}


def undo_batch(ids):
    errors = []
    session = None
    for item in dict.fromkeys(ids):
        with db() as c:
            row = c.execute(
                "SELECT * FROM pictures WHERE id=? AND day IS NOT NULL", (item,)
            ).fetchone()
            if not row:
                continue
            if row["status"] == "exporting":
                c.execute("DELETE FROM export_queue WHERE picture=?", (item,))
                c.execute(
                    "UPDATE pictures SET status='pending',modified=0 WHERE id=?",
                    (item,),
                )
                continue
            if row["status"] not in DECIDED:
                continue
        try:
            session = undo_review(row, session)
        except Exception:
            logger.exception("撤销作品 #%s 失败", item)
            errors.append(f"作品 #{item} 无法恢复预览或特征，已保留原决定")
    learning.changed()
    return {"errors": errors}


if storage.V2:
    from .training import router

    app.include_router(router)

app.mount("/", StaticFiles(directory=ROOT / "web", html=True), name="web")
