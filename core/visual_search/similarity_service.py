"""Photo-level filters and background operations for Smart Search."""

import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from core.photo_quality.burst_review import rank_group
from core.visual_search import get_encoder, get_index
from core.visual_search.index import _ROOT, _norm, check_cancelled
from core.visual_search.search import library_photos
from core.visual_search.similarity_groups import SimilarityReviews, find_groups


@dataclass(frozen=True)
class PhotoFilters:
    minimum: float = 0.50
    maximum: float = 1.0
    role: str = ""
    start: date | None = None
    end: date | None = None
    favorite: bool | None = None

    def __post_init__(self):
        if not -1 <= self.minimum <= self.maximum <= 1:
            raise ValueError("相似度下限不能高于上限")
        if self.start and self.end and self.start > self.end:
            raise ValueError("开始日期不能晚于结束日期")


def _path_key(path):
    return os.path.normcase(os.path.abspath(path))


class PhotoMetadata:
    """SQL read adapter. Every result is a path, even with multiple detections."""

    def __init__(self, path=None):
        self.path = Path(path or (_ROOT / "identity_db.sqlite"))

    def read(self, filters=None, cancelled=None):
        if not self.path.is_file():
            return [], set(), set()
        filters = filters or PhotoFilters()
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro",
                                    uri=True, timeout=1)) as db:
            roles = []
            serials = {}
            for role_id, name, kind in db.execute(
                    "SELECT id,name,type FROM identity_group ORDER BY type,created_at DESC,id DESC"):
                check_cancelled(cancelled)
                serials[kind] = serials.get(kind, 0) + 1
                label = {"fursuit_character": "兽装", "real_person": "人物"}.get(kind, "角色")
                roles.append((role_id, f"{label} · {name or ('未命名 #%03d' % serials[kind])}"))
            role_paths = set()
            if filters.role:
                for (path,) in db.execute(
                        "SELECT DISTINCT image_path FROM identity_image WHERE group_id=?",
                        (filters.role,)):
                    check_cancelled(cancelled)
                    role_paths.add(_path_key(path))
            favorites = set()
            if filters.favorite is not None:
                for (path,) in db.execute("SELECT image_path FROM favorite_image"):
                    check_cancelled(cancelled)
                    favorites.add(_path_key(path))
        return roles, role_paths, favorites


class SimilarityService:
    """Use the shared production index. The search page owns only review data."""

    def __init__(self, *, index=None, encoder=None, photos_dir=None, metadata=None, reviews=None):
        self.index = index
        self.encoder = encoder
        self.photos_dir = photos_dir
        self.metadata = metadata if metadata is not None else PhotoMetadata()
        self.reviews = reviews if reviews is not None else SimilarityReviews()

    def _prepare(self, cancelled, progress):
        index = self.index if self.index is not None else get_index()
        encoder = self.encoder if self.encoder is not None else get_encoder()
        if progress:
            progress("正在扫描照片目录", 0, 0)
        files = library_photos(self.photos_dir, cancelled)
        recovering = bool(index.load_error)
        def on_progress(done, total):
            if progress:
                progress("正在修复视觉索引" if recovering else "正在更新视觉索引", done, total)
        stats = index.add_images(files, encoder, progress_cb=on_progress, cancelled=cancelled)
        if index.load_error:
            raise RuntimeError(f"视觉索引无法恢复：{index.load_error}")
        return index, encoder, stats

    @staticmethod
    def _live(entries, cancelled):
        seen = set()
        for entry, score in entries:
            check_cancelled(cancelled)
            key = _path_key(entry["path"])
            try:
                stat = os.stat(entry["path"])
            except OSError:
                continue
            if (key in seen or (entry["size"], entry["mtime_ns"])
                    != (stat.st_size, stat.st_mtime_ns)):
                continue
            seen.add(key)
            yield entry, score

    def search(self, reference, filters, cancelled=None, progress=None, limit=200):
        if not Path(reference).is_file():
            raise FileNotFoundError("参考照片已移动或无法读取")
        roles, role_paths, favorites = self.metadata.read(filters, cancelled)
        index, encoder, stats = self._prepare(cancelled, progress)
        if not index.count():
            return {"photos": [], "count": 0, "roles": roles, "stats": stats}
        if progress:
            progress("正在查询相似照片", 0, 0)
        vector = index.image_vector(reference, encoder, cancelled)
        reference_key = _path_key(reference)
        candidates = []
        for photo, score in self._live(index.ranked_photos(vector), cancelled):
            key = _path_key(photo["path"])
            score = max(-1.0, min(1.0, score))
            if key == reference_key or not filters.minimum - 1e-6 <= score <= filters.maximum + 1e-6:
                continue
            if filters.role and key not in role_paths:
                continue
            if filters.favorite is not None and (key in favorites) != filters.favorite:
                continue
            candidates.append(dict(photo, score=score))
        candidates.sort(key=lambda photo: (-photo["score"], photo["path"]))
        if filters.start or filters.end:
            if progress:
                progress("正在查询拍摄日期", 0, 0)
            details = self.reviews.details(candidates, cancelled)
            valid = []
            for photo in candidates:
                check_cancelled(cancelled)
                taken = details[photo["path"]][0]
                if taken:
                    day = date.fromisoformat(taken[:10])
                    if ((filters.start is None or day >= filters.start)
                            and (filters.end is None or day <= filters.end)):
                        valid.append(dict(photo, taken_at=taken))
            candidates = valid
        return {"photos": candidates[:limit], "count": len(candidates), "roles": roles,
                "stats": stats}

    def groups(self, minimum, cancelled=None, progress=None):
        index, _, stats = self._prepare(cancelled, progress)
        entries, vectors = index.photo_snapshot(include_vectors=True)
        photos = [photo for photo, _ in self._live(((e, 0) for e in entries), cancelled)]
        if progress:
            progress("正在读取拍摄时间和视觉指纹", 0, 0)
        details = self.reviews.details(photos, cancelled, (
            lambda done, total: progress("正在读取拍摄时间和视觉指纹", done, total))
            if progress else None)
        for photo in photos:
            photo["taken_at"] = details[photo["path"]][0]
        if progress:
            progress("正在识别相似照片组", 0, 0)
        groups = find_groups(photos, vectors, details, minimum, cancelled, (
            lambda done, total: progress("正在识别相似照片组", done, total))
            if progress else None)
        decisions = self.reviews.decisions()
        present = {p["path"]: p for p in photos}
        discovered = {group["key"] for group in groups}
        for group in groups:
            group["state"], group["selected"] = decisions.get(
                group["key"], ("pending", None, None))[:2]
        for key, (state, selected, saved) in decisions.items():
            check_cancelled(cancelled)
            if key in discovered:
                continue
            members = [present[p["path"]] for p in saved["photos"] if p["path"] in present
                       and present[p["path"]]["md5"] == p["md5"]]
            if len(members) >= 2:
                live_paths = {p["path"] for p in members}
                groups.append(dict(saved, photos=members, state=state,
                                   selected=[path for path in selected if path in live_paths]))
        return {"groups": groups, "stats": stats}

    def recommend(self, group, cancelled=None, progress=None):
        def report(done, total):
            if progress:
                progress("正在比较组内画质", done, total)

        return rank_group(
            group["photos"], exact=group["kind"] == "exact",
            checkpoint=lambda: check_cancelled(cancelled), progress=report)
