from collections import Counter
from datetime import date

import numpy as np

from . import personal, storage
from .storage import db


def vectors(rows):
    return np.stack([np.frombuffer(r["vector"], dtype="<f4") for r in rows])


def predict(items, positive, negative):
    # Top neighbours retain small visual clusters even when other styles dominate.
    if not positive:
        if negative:
            return -(items @ vectors(negative).mean(axis=0))
        return np.zeros(len(items))
    anchors = vectors(positive)
    # Keep every saved image positive. Give closer matches to highly rated
    # keeps a modest boost even before the first negative example arrives.
    gain = np.array(
        [
            0.05 * (r["stars"] - 3) if r["status"] == "kept" and r["stars"] else 0
            for r in positive
        ],
        dtype=np.float32,
    )
    k = min(3, len(anchors))
    sim = np.empty(len(items))
    for start in range(0, len(items), 128):
        chunk = items[start : start + 128] @ anchors.T
        chunk += np.maximum(chunk, 0) ** 4 * gain
        sim[start : start + len(chunk)] = np.partition(chunk, -k, axis=1)[:, -k:].mean(
            axis=1
        )
    if not negative:
        return sim
    # Fit a class-balanced, regularized linear preference model on frozen features.
    pos = [r for r in positive if r["status"] == "kept"]
    pos = pos or positive
    samples = pos + negative
    train = vectors(samples)
    y = np.array([1] * len(pos) + [-1] * len(negative), dtype=np.float32)
    strength = np.array(
        [
            1 if not r["stars"] else (r["stars"] if sign > 0 else 6 - r["stars"]) / 3
            for r, sign in zip(samples, y)
        ],
        dtype=np.float32,
    )
    weights = strength / np.where(y > 0, len(pos), len(negative))
    center = train.mean(axis=0)
    train -= center
    w = np.zeros(items.shape[1], dtype=np.float32)
    for _ in range(35):
        w += 2 * (
            train.T @ (weights * y / (1 + np.exp(np.clip(y * (train @ w), -20, 20))))
            - 0.035 * w
        )
    learned = (items - center) @ w

    def scale(v):
        return (v - v.mean()) / max(float(v.std()), 0.001)

    alpha = min(0.75, 0.15 + min(len(pos), len(negative)) * 0.04)
    return (1 - alpha) * scale(sim) + alpha * scale(learned)


def apply_ratings(items, scores, feedback):
    """Blend up to five visually close ratings with the existing ranking."""
    if not feedback:
        return scores
    examples = vectors(feedback)
    targets = np.array([r["stars"] - 3 for r in feedback], dtype=np.float32)
    k = min(5, len(feedback))
    result = np.empty(len(items))
    for start in range(0, len(items), 128):
        similarities = items[start : start + 128] @ examples.T
        nearest = np.argpartition(similarities, -k, axis=1)[:, -k:]
        # Normalized embeddings: distant examples have little influence.
        # Three stars pulls the score toward neutral without voting either way.
        weights = np.maximum(np.take_along_axis(similarities, nearest, axis=1), 0) ** 4
        block = slice(start, start + len(similarities))
        result[block] = (scores[block] + (weights * targets[nearest]).sum(axis=1)) / (
            1 + weights.sum(axis=1)
        )
    return result


def learning_samples(c):
    positive, negative, feedback = [], [], []
    for row in c.execute(
        "SELECT status,stars,vector,tags FROM pictures WHERE vector IS NOT NULL AND "
        "(status IN ('seed','kept','rejected') OR (status='feedback' AND stars BETWEEN 1 AND 5))"
    ):
        if row["status"] == "feedback":
            feedback.append(row)
        elif row["status"] == "rejected":
            negative.append(row)
        else:
            positive.append(row)
    return positive, negative, feedback


def preference_scores(features, positive, negative, feedback):
    return apply_ratings(features, predict(features, positive, negative), feedback)


def publish(cfg, day=None, *, stop=None):
    day = day or date.today().isoformat()
    with db() as c:
        if storage.V2:
            c.execute("BEGIN IMMEDIATE")
        return _publish(c, cfg, day, stop)


def _publish(c, cfg, day, stop):
    prior = c.execute("SELECT artist FROM pictures WHERE day=?", (day,)).fetchall()
    want = cfg.count - len(prior)
    if want <= 0:
        return 0
    general_rating = {"Danbooru": "g", "Pixiv": "0"}
    preview = cfg.preview_dir
    exclude = (
        " AND NOT EXISTS(SELECT 1 FROM manual m WHERE m.fp=pictures.fp OR m.digest=pictures.digest)"
        if storage.V2
        else ""
    )
    rows = [
        r
        for r in c.execute(
            "SELECT id,site,rating,vector,thumb,artist FROM pictures WHERE status='pool' AND vector IS NOT NULL"
            + exclude
        )
        if (
            r["site"] == "本地"
            or (
                r["site"] in cfg.sites
                and (
                    not cfg.general or r["rating"] == general_rating.get(r["site"], "s")
                )
            )
        )
        and (preview / r["thumb"]).exists()
    ]
    if not rows:
        return 0
    features = vectors(rows)
    if storage.V2:
        data = personal.samples(c)
        has_samples = bool(data)
        mark_uncertain = True
        clues = personal.cues(c, data)
        scores = personal.predict(c, rows, features, data=data, clues=clues)
    else:
        positive, negative, feedback = learning_samples(c)
        scores = preference_scores(features, positive, negative, feedback)
        has_samples = bool(positive or negative or feedback)
        mark_uncertain = bool(negative)
    if storage.V2 and clues and stop is not None:
        from .learning import refine

        # Never hold a write transaction during inference. If inputs changed,
        # rank once from the latest snapshot without stale visual adjustments.
        signature = personal.epoch(c)
        c.commit()
        scores = refine(rows, scores, clues, preview, stop)
        if stop.is_set():
            return 0
        c.execute("BEGIN IMMEDIATE")
        if signature != personal.epoch(c):
            return _publish(c, cfg, day, None)
    picks = select(
        rows, features, scores, day, prior, want, has_samples, mark_uncertain
    )
    c.executemany(
        "UPDATE pictures SET status='pending', day=?, reason=?, score=? WHERE id=? AND status='pool'",
        picks,
    )
    return len(picks)


def select(rows, features, scores, day, prior, want, has_samples, mark_uncertain):
    """Apply quotas, artist limits and visual deduplication to scored candidates."""
    explore = np.random.default_rng().permutation(len(rows))
    picks = []
    seen = set()
    artists = Counter(r[0] for r in prior if r[0])

    def choose(order, n, label):
        if n <= 0:
            return
        for i in order:
            artist = rows[i]["artist"]
            if i in seen or (artist and artists[artist] >= 2):
                continue
            if seen and np.max(features[list(seen)] @ features[i]) > 0.993:
                continue
            seen.add(i)
            artists[artist] += 1
            picks.append((day, label, float(scores[i]), rows[i]["id"]))
            if len(picks) == want or n == 1:
                break
            n -= 1

    if has_samples:
        top = np.argsort(-scores, kind="stable")
        uncertain = np.argsort(abs(scores - np.median(scores)))
        choose(
            top,
            want - round(0.2 * want) - round(0.1 * want),
            "偏好匹配" if storage.V2 else "视觉匹配",
        )
        choose(explore, round(0.2 * want), "探索")
        choose(uncertain, want - len(picks), "待判断" if mark_uncertain else "探索")
    else:
        choose(explore, want, "探索")
    return picks
