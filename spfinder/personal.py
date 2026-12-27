"""SPFinder local edition. Positive keys are discoveries, negative keys manual examples."""

import hashlib
import json
import time
import zlib
from functools import lru_cache
from itertools import batched

import numpy as np

from . import storage

DIM = 1024
MODEL = "pixai-v1-f29e4752-pool1024"
MODEL_DIR = storage.LOCAL / "models/pixai"


def schema(c):
    c.executescript("""
    -- Cover the frequent status poll without loading picture vectors or error text.
    CREATE INDEX IF NOT EXISTS picture_counts ON pictures(status,vector IS NOT NULL,error IS NOT NULL);
    CREATE TABLE IF NOT EXISTS missing_picture(item INTEGER PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS manual (
        id INTEGER PRIMARY KEY AUTOINCREMENT, fp TEXT UNIQUE NOT NULL,
        digest TEXT NOT NULL UNIQUE, name TEXT NOT NULL, image BLOB NOT NULL,
        stars INTEGER NOT NULL CHECK(stars BETWEEN 1 AND 5),
        vector BLOB, changed REAL NOT NULL, error TEXT);
    CREATE TABLE IF NOT EXISTS pix (
        item INTEGER PRIMARY KEY, confidence BLOB NOT NULL);
    CREATE TABLE IF NOT EXISTS opinion (
        item INTEGER PRIMARY KEY, note TEXT NOT NULL, state TEXT NOT NULL,
        version TEXT NOT NULL, answer TEXT, image BLOB, error TEXT,
        retry REAL DEFAULT 0, attempts INTEGER DEFAULT 0, changed REAL NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS personal_fit (
        id INTEGER PRIMARY KEY CHECK(id=1), signature TEXT, weights BLOB NOT NULL,
        bias REAL, summary TEXT, updated REAL);
    CREATE TRIGGER IF NOT EXISTS drop_pix AFTER UPDATE OF vector ON pictures
    WHEN NEW.vector IS NULL BEGIN DELETE FROM pix WHERE item=NEW.id; END;
    CREATE TRIGGER IF NOT EXISTS forget_manual AFTER DELETE ON manual BEGIN
      DELETE FROM pix WHERE item=-OLD.id;
      DELETE FROM opinion WHERE item=-OLD.id;
    END;
    CREATE TRIGGER IF NOT EXISTS forget_discard AFTER UPDATE OF status ON pictures
    WHEN NEW.status IN ('deleted','skipped') BEGIN
        DELETE FROM opinion WHERE item=NEW.id;
        DELETE FROM pix WHERE item=NEW.id;
    END;
    """)
    if not any(col[1] == "changed" for col in c.execute("PRAGMA table_info(opinion)")):
        c.execute("ALTER TABLE opinion ADD COLUMN changed REAL NOT NULL DEFAULT 0")
    version = c.execute("SELECT val FROM meta WHERE k='vision_version'").fetchone()
    if version is None:
        if c.execute(
            "SELECT 1 FROM pictures WHERE vector IS NOT NULL LIMIT 1"
        ).fetchone():
            raise ValueError("旧向量不能在新版使用。请使用独立数据目录。")
        c.execute("INSERT INTO meta VALUES ('vision_version',?)", (json.dumps(MODEL),))
    elif json.loads(version[0]) != MODEL:
        raise ValueError("图像特征版本不匹配")


@lru_cache(maxsize=1)
def tags():
    return json.loads((MODEL_DIR / "config.json").read_text())["tags"]


def save_features(c, key, vec, probs):
    data = np.asarray(vec, dtype="<f4").reshape(-1)
    if data.size != DIM or not np.isfinite(data).all() or np.linalg.norm(data) < 1e-6:
        raise ValueError("视觉向量无效")
    scores = np.asarray(probs).reshape(-1)
    if len(scores) != len(tags()) or not np.isfinite(scores).all():
        raise ValueError("标签输出无效")
    v = (data / np.linalg.norm(data)).astype("<f4").tobytes()
    if key < 0:
        ok = c.execute(
            "UPDATE manual SET vector=?,error=NULL WHERE id=? AND vector IS NULL",
            (v, -key),
        )
    else:
        ok = c.execute(
            "UPDATE pictures SET vector=? WHERE id=? AND vector IS NULL AND status IN ('seed','pool','pending','exporting','kept','feedback','rejected')",
            (v, key),
        )
    if ok.rowcount:
        coded = zlib.compress(
            np.rint(scores.clip(0, 1) * 255).astype("u1").tobytes(), 1
        )
        c.execute("REPLACE INTO pix VALUES(?,?)", (key, coded))
        return True
    return False


def samples(c):
    # A later manual annotation of an existing picture is an override, never a second vote.
    return c.execute("""
        SELECT p.id,p.status,p.stars,p.vector,p.tags FROM pictures p
        WHERE status IN ('seed','kept','rejected','feedback') AND vector IS NOT NULL
          AND NOT EXISTS(SELECT 1 FROM manual m WHERE m.vector IS NOT NULL
                         AND (m.fp=p.fp OR m.digest=p.digest))
        UNION ALL
        SELECT -id,'manual',stars,vector,'' FROM manual WHERE vector IS NOT NULL
        ORDER BY 1
    """).fetchall()


def target(status, stars):
    if status == "seed":
        return 2.0
    if status == "kept":
        return 2.0 + 0.15 * (stars - 3) if stars else 2.0
    if status == "manual":
        return 0.5 * (stars - 1)
    if status == "rejected":
        return 0.0
    return (0.0, 0.0, 0.25, 1.0, 1.75, 2.0)[stars]


def fit(c, data=None):
    if data is None:
        data = samples(c)
    signature = hashlib.sha256((MODEL + "-ridge1-r1").encode())
    for r in data:
        signature.update(f"{r['id']}/{r['stars']}/{r['status']}".encode())
        signature.update(r["vector"])
    sig = signature.hexdigest()
    old = c.execute("SELECT * FROM personal_fit WHERE id=1").fetchone()
    if old and old["signature"] == sig:
        return np.frombuffer(old["weights"], dtype="<f4"), old["bias"]
    n = len(data)
    x = np.zeros((n, DIM), dtype=np.float64)
    y = np.empty(n, dtype=np.float64)
    for i, r in enumerate(data):
        x[i] = np.frombuffer(r["vector"], dtype="<f4")
        y[i] = target(r["status"], r["stars"])
    if n:
        mean = x.mean(axis=0)
        xc = x - mean
        yc = y - y.mean()
        if n < DIM:
            w = xc.T @ np.linalg.solve(xc @ xc.T + np.eye(n), yc)
        else:
            w = np.linalg.solve(xc.T @ xc + np.eye(DIM), xc.T @ yc)
        b = float(y.mean() - mean @ w)
    else:
        w, b = np.zeros(DIM), 1.0
    if not np.isfinite(w).all() or not np.isfinite(b):
        raise ValueError("训练结果无效")
    w = w.astype("<f4")
    summary = {
        "count": n,
        "positive": int(sum(y > 1)),
        "negative": int(sum(y < 1)),
        "neutral": int(sum(y == 1)),
        "model": MODEL,
    }
    c.execute(
        "REPLACE INTO personal_fit VALUES(1,?,?,?,?,?)",
        (sig, w.tobytes(), b, json.dumps(summary), time.time()),
    )
    return w, b


def refit():
    with storage.db() as c:
        c.execute("BEGIN IMMEDIATE")
        return fit(c)


@lru_cache(maxsize=1)
def tag_index():
    return {k: i for i, k in enumerate(tags())}


def cues(c, data=None):
    effective = {r["id"] for r in (samples(c) if data is None else data)}
    result = []
    for r in c.execute(
        "SELECT item,answer FROM opinion WHERE state='done' ORDER BY changed DESC, item"
    ):
        if r["item"] in effective and r["answer"]:
            result.append(json.loads(r["answer"]))
    return result


def signed_weights(items):
    votes = np.zeros(len(tags()), dtype=np.float32)
    for item in items:
        for field, direction in (("like_tags", 1), ("avoid_tags", -1)):
            for tag in set(item[field]):
                if tag in tag_index():
                    votes[tag_index()[tag]] += direction
    # Repeated feedback reinforces a cue without letting a repeated tag dominate.
    return np.sign(votes) * np.log1p(abs(votes))


def predict(c, records, features, *, data=None, clues=None):
    """Use one set of examples for fitting, cold start and note filtering."""
    if data is None:
        data = samples(c)
    w, b = fit(c, data)
    scores = features @ w + b
    if data and np.linalg.norm(w) < 1e-7:
        # A single outcome cannot identify a slope with an intercept.
        anchor = np.mean(
            [
                np.frombuffer(r["vector"], dtype="<f4")
                * (target(r["status"], r["stars"]) - 1)
                for r in data
            ],
            axis=0,
        )
        scores = scores + features @ anchor
    if clues is None:
        clues = cues(c, data)
    if clues:
        apply_tag_scores(c, records, scores, signed_weights(clues))
    return scores


def apply_tag_scores(c, records, scores, votes):
    """Apply confidence adjustments in bounded batches without changing input order."""
    indices = np.flatnonzero(votes)
    if not len(indices):
        return
    weights = votes[indices]
    divisor = max(1, float(np.linalg.norm(weights)))
    for batch in batched(enumerate(records), 512):
        ids = [record["id"] for _, record in batch]
        slots = ",".join("?" for _ in ids)
        blobs = dict(
            c.execute(f"SELECT item,confidence FROM pix WHERE item IN ({slots})", ids)
        )
        for i, record in batch:
            if (blob := blobs.get(record["id"])) is not None:
                p = np.frombuffer(zlib.decompress(blob), dtype="u1")[indices] / 255
                scores[i] += 0.7 * float(p @ weights) / divisor


def epoch(c):
    # Feedback, manual imports and completed analyses can all invalidate a shortlist.
    return tuple(
        tuple(row)
        for row in c.execute("""
        SELECT id,status,stars,modified,vector IS NOT NULL FROM pictures
        WHERE status IN ('seed','kept','feedback','rejected')
        UNION ALL SELECT -id,'manual',stars,changed,vector IS NOT NULL FROM manual
        UNION ALL SELECT item,version,0,0,1 FROM opinion WHERE state='done'
        ORDER BY 1,2
    """)
    )
