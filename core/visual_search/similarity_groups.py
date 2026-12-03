"""Photo-level similarity groups and durable review decisions."""

import hashlib
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import datetime
from itertools import combinations
from pathlib import Path

import numpy as np
from PIL import Image

from core.moments import capture_datetime
from core.visual_duplicates import photo_dhash
from core.visual_search.index import _ROOT, check_cancelled

DEFAULT_REVIEW_DB = _ROOT / "similarity_review.sqlite"
BURST_SECONDS = 15
MAX_GROUP_PHOTOS = 24


class SimilarityReviews:
    """Separate from identity, favorites, analysis cache and cleanup marks."""

    def __init__(self, path=None):
        self.path = Path(path or DEFAULT_REVIEW_DB)

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=3)
        try:
            db.executescript(
                """CREATE TABLE IF NOT EXISTS decisions (
                       group_key TEXT PRIMARY KEY, state TEXT NOT NULL,
                       selected TEXT NOT NULL, original_group TEXT NOT NULL);
                   CREATE TABLE IF NOT EXISTS photo_details (
                       path TEXT NOT NULL, md5 TEXT NOT NULL,
                       captured TEXT NOT NULL, dhash TEXT, PRIMARY KEY(path, md5));"""
            )
        except Exception:
            db.close()
            raise
        return db

    def details(self, photos, cancelled=None, progress=None):
        """The filename can supply a capture date, so include it in the cache key."""
        result = {}
        total = len(photos)
        with closing(self._connect()) as db:
            for i, photo in enumerate(photos):
                check_cancelled(cancelled)
                md5, path = photo["md5"], photo["path"]
                if path not in result:
                    row = db.execute(
                        "SELECT captured,dhash FROM photo_details WHERE path=? AND md5=?", (path, md5)
                    ).fetchone()
                    if row is None:
                        taken = capture_datetime(path, fallback_to_mtime=False)
                        try:
                            dhash = str(photo_dhash(path))
                        except (OSError, ValueError, Image.DecompressionBombError):
                            dhash = None
                        row = (taken.isoformat(timespec="seconds") if taken else "", dhash)
                        # Decode failure can be transient (offline drive or file lock).
                        if dhash is not None:
                            db.execute("DELETE FROM photo_details WHERE path=? AND md5<>?", (path, md5))
                            db.execute("INSERT OR REPLACE INTO photo_details VALUES (?,?,?,?)",
                                       (path, md5, *row))
                    result[path] = (row[0], int(row[1]) if row[1] is not None else None)
                if (i + 1) % 32 == 0 or i + 1 == total:
                    db.commit()
                    if progress:
                        progress(i + 1, total)
        return result

    def decisions(self):
        with closing(self._connect()) as db:
            return {key: (state, json.loads(selected), json.loads(group))
                    for key, state, selected, group in db.execute(
                        "SELECT group_key,state,selected,original_group FROM decisions")}

    def save(self, group, state, selected=()):
        if state not in {"confirmed", "ignored", "pending"}:
            raise ValueError("无效的审阅状态")
        members = {photo["path"] for photo in group["photos"]}
        selected = set(selected)
        if not selected <= members:
            raise ValueError("选择中含有不属于此组的照片")
        if state == "confirmed" and len(selected) < 2:
            raise ValueError("确认分组至少需要勾选两张照片")
        with closing(self._connect()) as db, db:
            if state == "pending":
                db.execute("DELETE FROM decisions WHERE group_key=?", (group["key"],))
            else:
                db.execute("INSERT OR REPLACE INTO decisions VALUES (?,?,?,?)",
                           (group["key"], state, json.dumps(sorted(selected), ensure_ascii=False),
                            json.dumps(group, ensure_ascii=False)))


def _group(kind, photos, score):
    photos = sorted(photos, key=lambda photo: (photo.get("taken_at", ""), photo["path"]))
    signature = sorted((p["path"], p["md5"]) for p in photos)
    key = hashlib.sha256(json.dumps([kind, signature], ensure_ascii=False).encode()).hexdigest()
    return {"key": key, "kind": kind, "photos": photos, "score": float(score)}


def find_groups(photos, vectors, details, min_similarity=0.86, cancelled=None, progress=None):
    """Exact copies, then bounded direct-match groups of unique content.

    Burst classification requires capture timestamps and similar structure.
    A common scene on its own is sufficient only for a visual recommendation.
    """
    by_id = defaultdict(list)
    for photo in photos:
        check_cancelled(cancelled)
        by_id[photo["id"]].append(photo)
    groups = []
    for items in by_id.values():
        if len(items) >= 2:
            groups.append(_group("exact", items, 1.0))
    if vectors is None or len(by_id) < 2:
        return groups

    indices = sorted(by_id)
    primary = [by_id[i][0] for i in indices]
    matrix = vectors[indices]
    dates = []
    hashes = []
    for photo in primary:
        captured, fingerprint = details[photo["path"]]
        dates.append(datetime.fromisoformat(captured) if captured else None)
        hashes.append(fingerprint)

    assigned = set()
    # Find bursts first, so a same-scene photo taken later cannot hide a burst.
    timed = sorted((i for i, value in enumerate(dates) if value is not None),
                   key=lambda i: (dates[i], primary[i]["path"]))
    for pos, i in enumerate(timed):
        check_cancelled(cancelled)
        if i in assigned or hashes[i] is None:
            continue
        chosen = [i]
        for next_pos in range(pos + 1, len(timed)):
            j = timed[next_pos]
            if (dates[j] - dates[i]).total_seconds() > BURST_SECONDS or len(chosen) == MAX_GROUP_PHOTOS:
                break
            check_cancelled(cancelled)
            if j in assigned or hashes[j] is None:
                continue
            if (all((hashes[k] ^ hashes[j]).bit_count() <= 6 for k in chosen)
                    and np.all(matrix[chosen] @ matrix[j] >= min_similarity)):
                chosen.append(j)
        if len(chosen) > 1:
            assigned.update(chosen)
            score = min(float(matrix[a] @ matrix[b]) for a, b in combinations(chosen, 2))
            groups.append(_group("burst", [primary[j] for j in chosen], min(1.0, score)))

    for start in range(0, len(primary), 16):
        check_cancelled(cancelled)
        scores = matrix[start:start + 16] @ matrix.T
        for i, row in enumerate(scores, start):
            check_cancelled(cancelled)
            if i in assigned:
                continue
            candidates = np.flatnonzero(row >= min_similarity)
            ordered = sorted((int(j) for j in candidates if j != i and j not in assigned),
                             key=lambda j: (-row[j], primary[j]["path"]))
            chosen = [i]
            for j in ordered:
                check_cancelled(cancelled)
                if len(chosen) >= MAX_GROUP_PHOTOS:
                    break
                if np.all(matrix[chosen] @ matrix[j] >= min_similarity):
                    chosen.append(j)
            if len(chosen) < 2:
                continue
            assigned.update(chosen)
            pairs = list(combinations(chosen, 2))
            close_structure = all(hashes[a] is not None and hashes[b] is not None
                                  and (hashes[a] ^ hashes[b]).bit_count() <= 6 for a, b in pairs)
            kind = "near" if close_structure else "similar"
            score = min(float(matrix[a] @ matrix[b]) for a, b in pairs)
            groups.append(_group(kind, [primary[j] for j in chosen], min(1.0, score)))
        if progress:
            progress(min(start + len(scores), len(primary)), len(primary))
    priorities = {"exact": 0, "burst": 1, "near": 2, "similar": 3}
    return sorted(groups, key=lambda group: (priorities[group["kind"]], -group["score"], group["key"]))
