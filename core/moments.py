"""Local, non-destructive storage and time-based suggestions for Moments."""

from __future__ import annotations

import os
import re
import sqlite3
import sys
import uuid
import json
from collections import Counter
from datetime import datetime
from pathlib import Path


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}


def _app_root():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


DEFAULT_DB = _app_root() / "moments.sqlite"


def normalize_path(path):
    """Return the same absolute slash-normalized form used by the photo UI."""
    return os.path.abspath(os.fspath(path)).replace("\\", "/")


def _parse_exif_datetime(value):
    value = str(value or "").strip()
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            pass
    return None


_FILENAME_DATES = (
    re.compile(r"(?<!\d)(20\d{2})(\d{2})(\d{2})[_-]?(\d{2})(\d{2})(\d{2})(?!\d)"),
    re.compile(r"(?<!\d)(20\d{2})[-_](\d{2})[-_](\d{2})[ _-](\d{2})[-_.](\d{2})[-_.](\d{2})(?!\d)"),
)


def capture_datetime(path, *, fallback_to_mtime=True):
    """Read capture time without modifying the image, falling back to mtime."""
    path = normalize_path(path)
    try:
        from PIL import Image

        with Image.open(path) as image:
            exif = image.getexif()
            original = _parse_exif_datetime(exif.get_ifd(0x8769).get(36867))
            if original is not None:
                return original
            for tag in (36867, 36868, 306):  # DateTimeOriginal, Digitized, DateTime
                parsed = _parse_exif_datetime(exif.get(tag))
                if parsed is not None:
                    return parsed
    except Exception:
        pass

    name = Path(path).stem
    for pattern in _FILENAME_DATES:
        match = pattern.search(name)
        if match:
            try:
                return datetime(*map(int, match.groups()))
            except ValueError:
                pass
    if not fallback_to_mtime:
        return None
    try:
        return datetime.fromtimestamp(os.path.getmtime(path))
    except OSError:
        return None


def discover_photos(root, cancelled=None):
    """Recursively discover photos while allowing long scans to cancel."""
    root = Path(root)
    if not root.is_dir():
        return []
    photos = []
    for current_root, dirs, files in os.walk(root):
        if cancelled and cancelled():
            return []
        dirs.sort()
        for name in sorted(files):
            if cancelled and cancelled():
                return []
            path = Path(current_root) / name
            if path.suffix.lower() in IMAGE_EXTENSIONS:
                photos.append(normalize_path(path))
    return sorted(photos)


def suggest_groups(paths, excluded=None, max_gap_minutes=120, min_assets=2,
                   cancelled=None):
    """Group unassigned photos by capture time. This performs no writes."""
    excluded = {normalize_path(path) for path in (excluded or ())}
    timed = []
    for path in paths:
        if cancelled and cancelled():
            return []
        normalized = normalize_path(path)
        if normalized in excluded or not os.path.isfile(normalized):
            continue
        taken = capture_datetime(normalized)
        if taken is not None:
            timed.append((taken, normalized))
    timed.sort(key=lambda item: (item[0], item[1]))

    groups = []
    current = []
    gap_seconds = max(1, int(max_gap_minutes)) * 60
    for item in timed:
        if current and (item[0] - current[-1][0]).total_seconds() > gap_seconds:
            if len(current) >= max(1, int(min_assets)):
                groups.append(current)
            current = []
        current.append(item)
    if len(current) >= max(1, int(min_assets)):
        groups.append(current)

    suggestions = []
    for group in groups:
        start, end = group[0][0], group[-1][0]
        suggestions.append({
            "title": start.strftime("%Y年%m月%d日的时刻"),
            "event_start": start.isoformat(timespec="seconds"),
            "event_end": end.isoformat(timespec="seconds"),
            "assets": [path for _, path in group],
        })
    return suggestions


def summarize_context(paths, identity_db_path=None, analysis_cache_path=None,
                      cancelled=None):
    """Read existing role/category data for a moment without loading AI models."""
    normalized = list(dict.fromkeys(normalize_path(path) for path in (paths or ())))
    result = {"roles": [], "categories": [], "analyzed": 0, "errors": []}
    if not normalized:
        return result

    role_rows = {}
    db_path = Path(identity_db_path or (_app_root() / "identity_db.sqlite"))
    if db_path.is_file():
        try:
            uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
            with sqlite3.connect(uri, uri=True, timeout=5) as conn:
                for offset in range(0, len(normalized), 350):
                    if cancelled and cancelled():
                        return result
                    chunk = normalized[offset:offset + 350]
                    marks = ",".join("?" for _ in chunk)
                    rows = conn.execute(
                        f"""WITH serials AS (
                                SELECT id,name,type,
                                       ROW_NUMBER() OVER (
                                           PARTITION BY type
                                           ORDER BY created_at DESC,id DESC) AS serial
                                FROM identity_group
                            )
                            SELECT DISTINCT s.id,s.name,s.type,s.serial
                            FROM identity_image i
                            JOIN serials s ON s.id=i.group_id
                            WHERE i.group_id<>'' AND i.image_path IN ({marks})""",
                        chunk,
                    ).fetchall()
                    for row in rows:
                        role_rows[row[0]] = row
        except (OSError, sqlite3.Error) as exc:
            result["errors"].append(f"角色信息读取失败：{exc}")

    if role_rows:
        from core.identity.naming import display_name
        result["roles"] = sorted(
            display_name(row[1], row[2], row[3])
            for row in role_rows.values())

    cache_path = Path(analysis_cache_path or (_app_root() / "analysis_cache.json"))
    if cache_path.is_file() and not (cancelled and cancelled()):
        try:
            with open(cache_path, "r", encoding="utf-8") as stream:
                cache = json.load(stream)
            if not isinstance(cache, dict):
                raise ValueError("缓存结构不是对象")
            categories = Counter()
            root = _app_root()
            for path in normalized:
                if cancelled and cancelled():
                    return result
                candidates = [path]
                try:
                    candidates.append(os.path.relpath(path, root).replace("\\", "/"))
                except ValueError:
                    pass
                entry = next((cache.get(key) for key in candidates if cache.get(key)), None)
                if not isinstance(entry, dict):
                    continue
                result["analyzed"] += 1
                label = str(entry.get("_category_cn") or "").strip()
                if not label:
                    for key in ("layer3", "layer2", "layer1"):
                        layer = entry.get(key)
                        if isinstance(layer, dict):
                            label = str(layer.get("label_cn") or layer.get("label") or "").strip()
                        if label:
                            break
                if not label:
                    label = str(entry.get("category") or "").strip()
                if label:
                    categories[label] += 1
            result["categories"] = categories.most_common(5)
        except (OSError, ValueError) as exc:
            result["errors"].append(f"分析缓存读取失败：{exc}")
    return result


class MomentStore:
    """Small SQLite store independent from identity and AI caches."""

    FIELDS = {
        "title", "mood", "mood_intensity", "note", "event_start",
        "event_end", "location", "atmosphere",
    }

    def __init__(self, db_path=None):
        self.db_path = str(Path(db_path or DEFAULT_DB))
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _initialize(self):
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS moment (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    mood TEXT NOT NULL DEFAULT '',
                    mood_intensity INTEGER NOT NULL DEFAULT 0,
                    note TEXT NOT NULL DEFAULT '',
                    event_start TEXT NOT NULL DEFAULT '',
                    event_end TEXT NOT NULL DEFAULT '',
                    location TEXT NOT NULL DEFAULT '',
                    atmosphere TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS moment_asset (
                    moment_id TEXT NOT NULL,
                    asset_path TEXT NOT NULL,
                    captured_at TEXT NOT NULL DEFAULT '',
                    position INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (moment_id, asset_path),
                    FOREIGN KEY (moment_id) REFERENCES moment(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_moment_event_start
                    ON moment(event_start DESC);
                CREATE INDEX IF NOT EXISTS idx_moment_asset_path
                    ON moment_asset(asset_path);
            """)

    @staticmethod
    def _clean_fields(values):
        result = {}
        for key, value in values.items():
            if key not in MomentStore.FIELDS:
                continue
            if key == "mood_intensity":
                result[key] = max(0, min(10, int(value or 0)))
            else:
                result[key] = str(value or "").strip()
        return result

    @staticmethod
    def _assets(paths):
        unique = []
        seen = set()
        for path in paths or ():
            normalized = normalize_path(path)
            if normalized not in seen:
                unique.append(normalized)
                seen.add(normalized)
        return unique

    def create(self, title, assets=None, **fields):
        title = str(title or "").strip()
        if not title:
            raise ValueError("时刻标题不能为空")
        values = self._clean_fields(fields)
        values["title"] = title
        moment_id = uuid.uuid4().hex[:12]
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO moment
                   (id,title,mood,mood_intensity,note,event_start,event_end,
                    location,atmosphere,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (moment_id, values["title"], values.get("mood", ""),
                 values.get("mood_intensity", 0), values.get("note", ""),
                 values.get("event_start", ""), values.get("event_end", ""),
                 values.get("location", ""), values.get("atmosphere", ""),
                 now, now),
            )
            self._replace_assets(conn, moment_id, assets or ())
        return moment_id

    def update(self, moment_id, assets=None, **fields):
        values = self._clean_fields(fields)
        if "title" in values and not values["title"]:
            raise ValueError("时刻标题不能为空")
        with self._connect() as conn:
            if values:
                values["updated_at"] = datetime.now().isoformat(timespec="seconds")
                clause = ", ".join(f"{key}=?" for key in values)
                cursor = conn.execute(
                    f"UPDATE moment SET {clause} WHERE id=?",
                    (*values.values(), str(moment_id)),
                )
                if cursor.rowcount == 0:
                    raise KeyError(f"时刻不存在: {moment_id}")
            elif conn.execute("SELECT 1 FROM moment WHERE id=?", (moment_id,)).fetchone() is None:
                raise KeyError(f"时刻不存在: {moment_id}")
            if assets is not None:
                self._replace_assets(conn, moment_id, assets)

    def _replace_assets(self, conn, moment_id, paths):
        conn.execute("DELETE FROM moment_asset WHERE moment_id=?", (moment_id,))
        for position, path in enumerate(self._assets(paths)):
            conn.execute(
                """INSERT INTO moment_asset
                   (moment_id,asset_path,captured_at,position) VALUES (?,?,?,?)""",
                (moment_id, path, "", position),
            )

    def delete(self, moment_id):
        """Delete metadata only. Asset files are never touched."""
        with self._connect() as conn:
            return conn.execute("DELETE FROM moment WHERE id=?", (moment_id,)).rowcount > 0

    @staticmethod
    def _row_dict(row):
        return dict(row) if row is not None else None

    def get(self, moment_id):
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM moment WHERE id=?", (moment_id,)).fetchone()
            result = self._row_dict(row)
            if result is None:
                return None
            assets = conn.execute(
                """SELECT asset_path,captured_at,position FROM moment_asset
                   WHERE moment_id=? ORDER BY position, captured_at, asset_path""",
                (moment_id,),
            ).fetchall()
            result["assets"] = [dict(asset) for asset in assets]
            result["asset_count"] = len(assets)
            return result

    def list(self, query="", mood="", limit=500):
        query, mood = str(query or "").strip(), str(mood or "").strip()
        where, params = [], []
        if query:
            needle = f"%{query}%"
            where.append("""(m.title LIKE ? OR m.note LIKE ? OR m.mood LIKE ?
                           OR m.location LIKE ? OR m.atmosphere LIKE ?
                           OR EXISTS (SELECT 1 FROM moment_asset a
                                      WHERE a.moment_id=m.id AND a.asset_path LIKE ?))""")
            params.extend([needle] * 6)
        if mood:
            where.append("m.mood LIKE ?")
            params.append(f"%{mood}%")
        sql = """SELECT m.*, COUNT(a.asset_path) AS asset_count,
                        MIN(a.asset_path) AS cover_path
                 FROM moment m LEFT JOIN moment_asset a ON a.moment_id=m.id"""
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " GROUP BY m.id ORDER BY COALESCE(NULLIF(m.event_start,''),m.created_at) DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with self._connect() as conn:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]

    def assigned_paths(self):
        with self._connect() as conn:
            rows = conn.execute("SELECT DISTINCT asset_path FROM moment_asset").fetchall()
            return {row[0] for row in rows}

    def moods(self):
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT mood FROM moment WHERE mood<>'' ORDER BY mood"
            ).fetchall()
            return [row[0] for row in rows]

    def count(self):
        with self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM moment").fetchone()[0])

