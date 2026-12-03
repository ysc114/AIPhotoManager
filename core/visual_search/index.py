# core/visual_search/index.py
r"""
FAISS 视觉索引 + metadata —— 独立于 identity_db.sqlite（不碰角色数据）。

磁盘布局（项目 cache/visual_search/，已被 .gitignore 的 cache/ 覆盖）：
    index.faiss      FAISS IndexFlatIP（余弦 = 内积，向量已归一化）
    metadata.json    {"version", "model": {model_name/pretrained/
                     embedding_dimension/model_version}, "entries":
                     [{id, path, md5, size, mtime_ns}]}

关键保证：
- 模型不一致（换模型后旧 index）→ 直接抛错，不悄悄混用不同模型 embedding
- 增量：已索引(md5+size+mtime 不变)直接复用；MD5 完全重复的照片
  不重复计算 embedding（与 MD5 去重逻辑一致）
- 线程安全：保存用临时文件 + os.replace
- 中文路径安全：索引读写改走 faiss.serialize_index()/deserialize_index()
  + Python 文件 I/O。faiss 自带的路径式 I/O 在非 ASCII 目录
  （如 ...\Desktop\同步\...）下会直接失败，导致索引永远写不出盘。
"""

import hashlib
import json
import os
import sys
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path

import numpy as np

from core.duplicates import cached_md5
from core.visual_search.query import expand_queries

_ROOT = (Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
         else Path(__file__).resolve().parents[2])
_DEFAULT_DIR = str(_ROOT / "cache" / "visual_search")

_PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp"}

# 分批落盘粒度：每编码 N 张保存一次；中断后可从上次进度续建
SAVE_CHUNK = 25


class VisualSearchModelMismatch(RuntimeError):
    """索引模型与当前编码器模型不一致（禁止混用 embedding）。"""


class VisualSearchCancelled(Exception):
    """Cooperative cancellation between files or FAISS batches."""


def check_cancelled(cancelled):
    if cancelled and cancelled():
        raise VisualSearchCancelled()


def _unit_vector(vector, dim):
    vector = np.asarray(vector, dtype=np.float32).reshape(-1)
    if vector.size != dim or not np.isfinite(vector).all():
        raise ValueError("无效的视觉向量或向量维度不匹配")
    length = np.linalg.norm(vector)
    if not np.isfinite(length) or length <= 0:
        raise ValueError("视觉向量长度无效")
    return np.ascontiguousarray(vector / length)


def _norm(p):
    return str(Path(p).resolve()).replace("\\", "/")


def _read_faiss_index(path, faiss_module, expected_digest=None):
    """读取 FAISS 索引文件，返回 (index, 是否旧格式)。

    新格式 = faiss.serialize_index() 字节（Python 文件 I/O，中文路径安全）。
    旧格式 = faiss.write_index() 写的原生文件；此时复制到 ASCII 临时路径
    读取一次，由调用方按新格式重写（faiss 路径式 I/O 不支持非 ASCII 路径）。
    """
    with open(path, "rb") as fh:
        blob = fh.read()
    if expected_digest and hashlib.sha256(blob).hexdigest() != expected_digest:
        raise ValueError("FAISS 向量与元数据不属于同一次保存")
    try:
        idx = faiss_module.deserialize_index(np.frombuffer(blob, dtype=np.uint8))
        if idx is not None and int(getattr(idx, "d", 0)) > 0:
            return idx, False
    except Exception:
        pass
    fd, tmp = tempfile.mkstemp(prefix="vs_legacy_", suffix=".faiss")
    os.close(fd)
    try:
        with open(tmp, "wb") as fh:
            fh.write(blob)
        return faiss_module.read_index(tmp), True
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


class VisualSearchIndex:
    """FAISS 向量索引 + 元数据（photo_id = 向量在索引中的位置）。"""

    def __init__(self, cache_dir=None):
        self.dir = Path(cache_dir) if cache_dir else Path(_DEFAULT_DIR)
        self._lock = threading.RLock()
        self._update_lock = threading.RLock()
        self._index = None          # faiss IndexFlatIP
        self._model = None          # 已记录模型信息
        self._entries = []          # [{id, path, md5, size, mtime_ns}]
        self._md5_set = set()
        self._aliases = {}          # exact copies: path -> file record, no extra vector
        self._reference_cache = OrderedDict()
        self._dirty = False
        self._loaded = False
        self._load_error = None
        self._load()

    # --------------------------------------------------------
    # 路径
    # --------------------------------------------------------
    @property
    def index_path(self):
        return str(self.dir / "index.faiss")

    @property
    def metadata_path(self):
        return str(self.dir / "metadata.json")

    # --------------------------------------------------------
    # 加载 / 保存
    # --------------------------------------------------------
    def _load(self):
        self._cleanup_temp_files()
        has_index = os.path.isfile(self.index_path)
        has_metadata = os.path.isfile(self.metadata_path)
        if not (has_index and has_metadata):
            if has_index or has_metadata:
                self._load_error = "视觉索引文件不完整"
            self._loaded = True
            return
        try:
            import faiss
        except ImportError as e:
            raise RuntimeError("缺少 faiss：pip install faiss-cpu") from e
        with self._lock:
            try:
                with open(self.metadata_path, "r", encoding="utf-8") as fh:
                    meta = json.load(fh)
                if not isinstance(meta, dict):
                    raise ValueError("视觉索引元数据格式错误")
                index, legacy = _read_faiss_index(
                    self.index_path, faiss, meta.get("index_sha256"))
                entries = meta["entries"]
                model = meta["model"]
                if (not isinstance(entries, list) or len(entries) != index.ntotal
                        or not isinstance(model, dict)
                        or model.get("embedding_dimension") != index.d
                        or index.metric_type != faiss.METRIC_INNER_PRODUCT
                        or not all(isinstance(e, dict) and e.get("path") and e.get("md5")
                                   and e.get("id") == i for i, e in enumerate(entries))):
                    raise ValueError("视觉索引条目、维度或度量不匹配")
                aliases = meta.get("aliases", {})
                if not isinstance(aliases, dict) or not all(
                        isinstance(e, dict) and e.get("path") == p and e.get("md5")
                        for p, e in aliases.items()):
                    raise ValueError("视觉索引副本记录格式错误")
            except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError) as e:
                print(f"[visual_search] 索引加载失败，视为空索引: {e}")
                self._load_error = str(e)
                self._index = None
                self._entries = []
                self._model = None
                self._md5_set = set()
                self._loaded = True
                return
            self._index = index
            self._model = model
            self._entries = entries
            self._md5_set = {e.get("md5") for e in self._entries if e.get("md5")}
            self._aliases = {p: e for p, e in aliases.items() if e["md5"] in self._md5_set}
            self._loaded = True
            if legacy:
                # 旧格式索引：立刻按新格式重写（失败不影响本次加载）
                try:
                    self._save()
                except Exception as e:
                    print(f"[visual_search] 旧索引格式升级失败（忽略）: {e}")

    @property
    def load_error(self):
        """索引文件加载错误；缺失索引不是错误。"""
        return self._load_error

    def _save(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        import faiss
        # 内存序列化 + Python 写文件：绕开 faiss 路径式 I/O 的中文路径缺陷
        blob = faiss.serialize_index(self._index).tobytes()
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(prefix=".index_tmp_", dir=str(self.dir))
            with os.fdopen(fd, "wb") as fh:
                fh.write(blob)
            os.replace(tmp, self.index_path)
            tmp = None
        finally:
            if tmp and os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        data = {
            "version": 1,
            "model": self._model,
            "entries": self._entries,
            "aliases": self._aliases,
            "index_sha256": hashlib.sha256(blob).hexdigest(),
        }
        fd, tmp2 = tempfile.mkstemp(
            prefix=".meta_tmp_", suffix=".json", dir=str(self.dir))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False)
            os.replace(tmp2, self.metadata_path)
        finally:
            if os.path.exists(tmp2):
                try:
                    os.remove(tmp2)
                except OSError:
                    pass
        self._dirty = False
        self._load_error = None

    def _cleanup_temp_files(self):
        """清理历史上「写盘中途退出」遗留的临时文件。"""
        try:
            stale = list(self.dir.glob(".index_tmp_*")) + list(self.dir.glob(".meta_tmp_*"))
        except OSError:
            return
        for p in stale:
            try:
                p.unlink()
            except OSError:
                pass

    # --------------------------------------------------------
    # 模型一致性
    # --------------------------------------------------------
    def check_model(self, model_info):
        """当前编码器模型必须与索引已记录模型一致，否则拒绝混用。"""
        if self._model is None:
            return
        for key in ("model_name", "pretrained", "embedding_dimension", "model_version"):
            if key == "model_version" and (
                    self._model.get(key) in (None, "", "unknown")
                    or model_info.get(key) in (None, "", "unknown")):
                continue
            if self._model.get(key) != model_info.get(key):
                raise VisualSearchModelMismatch(
                    f"索引模型({self._model.get(key)})与当前模型"
                    f"({model_info.get(key)})不一致，请在设置中重建视觉索引。")

    def _check_encoder_names(self, encoder):
        if self._model:
            self.check_model(dict(
                self._model, model_name=encoder.model_name, pretrained=encoder.pretrained,
                model_version=getattr(encoder, "version", None)))

    # --------------------------------------------------------
    # 加入照片（增量 + MD5 去重）
    # --------------------------------------------------------
    def prune_missing(self):
        """清理「文件已不存在」的条目（删照片后索引与状态才不漂）。

        起因：重复照片清理 / 手动删除后，索引仍留着死路径——
        语义搜索会返回打不开的结果，状态行「已索引 N」也高于实际；
        更麻烦的是这些 md5 会残留在 _md5_set 里，导致重新导入的同内容照片
被误判为「重复」而永远不入索引。

        返回被清理的条目数。
        """
        with self._update_lock, self._lock:
            return self._remove_paths({
                e["path"] for e in (*self._entries, *self._aliases.values())
                if not self._is_alive(e)
            })

    def _remove_paths(self, paths):
        """Caller owns both locks. Promote an unchanged duplicate when possible."""
        if not paths:
            return 0
        aliases = {p: e for p, e in self._aliases.items() if p not in paths}
        by_hash = {}
        for path, entry in sorted(aliases.items()):
            if self._matches_disk(entry):
                by_hash.setdefault(entry["md5"], path)
        entries, removed_ids = [], []
        removed = len(self._aliases) - len(aliases)
        for i, entry in enumerate(self._entries):
            if entry["path"] in paths:
                removed += 1
                replacement = by_hash.get(entry["md5"])
                if replacement is None:
                    removed_ids.append(i)
                    continue
                entry = aliases.pop(replacement)
            entries.append(dict(entry, id=len(entries)))
        if removed_ids:
            count = self._index.remove_ids(np.asarray(removed_ids, dtype=np.int64))
            if count != len(removed_ids):
                raise RuntimeError("视觉索引未能移除所有已失效向量")
        if removed:
            self._entries = entries
            self._md5_set = {e["md5"] for e in entries}
            self._aliases = {p: e for p, e in aliases.items()
                             if e["md5"] in self._md5_set}
            self._dirty = True
            self._save()
        return removed

    @staticmethod
    def _matches_disk(entry):
        try:
            stat = os.stat(entry["path"])
            return (stat.st_size, stat.st_mtime_ns) == (entry["size"], entry["mtime_ns"])
        except OSError:
            return False

    def add_images(self, image_paths, encoder, progress_cb=None, cancelled=None):
        """批量加入：只编码新照片；已索引 / MD5 重复的直接复用。

        返回 {"new": int, "skipped_existing": int, "skipped_md5": int,
              "failed": int, "total": int}
        """
        while not self._update_lock.acquire(timeout=0.1):
            check_cancelled(cancelled)
        try:
            return self._add_images(list(image_paths), encoder, progress_cb, cancelled)
        finally:
            self._update_lock.release()

    def _add_images(self, image_paths, encoder, progress_cb, cancelled):
        check_cancelled(cancelled)
        if self._model:
            if hasattr(encoder, "model_name"):
                self._check_encoder_names(encoder)
            else:
                self.check_model(encoder.model_info())
        known = self._aliases | {e["path"]: e for e in self._entries}
        dead = set()
        refreshed = {}
        for path, entry in known.items():
            check_cancelled(cancelled)
            if not self._is_alive(entry):
                dead.add(path)
        pending = {}
        skipped_existing = failed = 0
        seen_paths = set()
        for p in image_paths:
            check_cancelled(cancelled)
            path = _norm(p)
            if path in seen_paths:
                continue
            seen_paths.add(path)
            try:
                st = os.stat(path)
                old = known.get(path)
                if old and (old.get("size"), old.get("mtime_ns")) == (st.st_size, st.st_mtime_ns):
                    if path in self._aliases:
                        pending.setdefault(old["md5"], []).append(old)
                    else:
                        skipped_existing += 1
                    continue
                md5 = cached_md5(path)
            except OSError:
                failed += 1
                if path in known:
                    dead.add(path)
                continue
            entry = {"path": path, "md5": md5, "size": st.st_size,
                     "mtime_ns": st.st_mtime_ns}
            if old and old["md5"] == md5 and path not in self._aliases:
                refreshed[path] = entry
                skipped_existing += 1
                continue
            if old and old["md5"] != md5:
                dead.add(path)
            pending.setdefault(md5, []).append(entry)

        with self._lock:
            for entry in self._entries:
                if entry["path"] in refreshed:
                    entry.update(refreshed[entry["path"]])
                    self._dirty = True
            self._remove_paths(dead)
            canonical_paths = {e["path"] for e in self._entries}
            to_encode = {}
            skipped_md5 = 0
            for md5, group in pending.items():
                if md5 in self._md5_set:
                    for entry in group:
                        path = entry["path"]
                        if path not in canonical_paths:
                            skipped_md5 += 1
                            if self._aliases.get(path) != entry:
                                self._aliases[path] = entry
                                self._dirty = True
                else:
                    to_encode[md5] = group
                    skipped_md5 += len(group) - 1
            if self._dirty:
                self._save()

        todo = list(to_encode.values())
        model_info = encoder.model_info() if todo else None
        if model_info:
            self.check_model(model_info)
        new_count = 0
        done = 0
        total_encode = len(todo)
        for start in range(0, total_encode, SAVE_CHUNK):
            check_cancelled(cancelled)
            chunk = todo[start:start + SAVE_CHUNK]
            dim = model_info["embedding_dimension"]

            def _progress(cur, _total, _base=done):
                check_cancelled(cancelled)
                if progress_cb:
                    progress_cb(min(_base + cur, total_encode), total_encode)

            encoded = encoder.encode_batch(
                [group[0]["path"] for group in chunk], progress_cb=_progress)
            done += len(chunk)
            vectors = []
            for group, vec in zip(chunk, encoded, strict=True):
                try:
                    if vec is None or not self._matches_disk(group[0]):
                        raise ValueError("照片无法编码或编码期间已发生变化")
                    vectors.append((group, _unit_vector(vec, dim)))
                except (TypeError, ValueError):
                    failed += 1
            if not vectors:
                continue
            with self._lock:
                import faiss
                if self._index is None:
                    self._index = faiss.IndexFlatIP(dim)
                    self._model = model_info
                self._index.add(np.stack([vec for _, vec in vectors]))
                for group, _ in vectors:
                    primary = group[0]
                    self._entries.append(dict(primary, id=len(self._entries)))
                    self._md5_set.add(primary["md5"])
                    self._aliases.update((e["path"], e) for e in group[1:]
                                         if self._matches_disk(e))
                self._dirty = True
                self._save()
            new_count += len(vectors)
        return {
            "new": new_count,
            "skipped_existing": skipped_existing,
            "skipped_md5": skipped_md5,
            "failed": failed,
            "total": len(image_paths),
        }

    def add_image(self, image_path, encoder):
        return self.add_images([image_path], encoder)

    # --------------------------------------------------------
    # 搜索
    # --------------------------------------------------------
    def count(self):
        return len(self._entries)

    def model_info(self):
        return self._model

    def photo_snapshot(self, include_vectors=False):
        """Return one row per path. Copies share the primary photo's vector ID."""
        with self._lock:
            entries = [dict(e) for e in self._entries]
            ids = {e["md5"]: e["id"] for e in entries}
            entries.extend(dict(e, id=ids[e["md5"]]) for e in self._aliases.values())
            vectors = (self._index.reconstruct_n(0, self._index.ntotal)
                       if include_vectors and self._index is not None and self._index.ntotal
                       else None)
        return entries, vectors

    def vectors_for_paths(self, paths):
        """Read only selected paths' vectors. Identical files share an index row."""
        wanted = set(paths)
        with self._lock:
            ids = {entry["md5"]: entry["id"] for entry in self._entries}
            rows = [dict(entry) for entry in self._entries if entry["path"] in wanted]
            rows.extend(dict(entry, id=ids[entry["md5"]]) for entry in self._aliases.values()
                        if entry["path"] in wanted)
            if not rows:
                return rows, None
            positions = np.asarray([row["id"] for row in rows], dtype=np.int64)
            unique, inverse = np.unique(positions, return_inverse=True)
            return rows, self._index.reconstruct_batch(unique)[inverse]

    def search(self, query_vector, top_k=20):
        """按归一化向量搜索：返回 [(entry, similarity)] 降序。"""
        with self._lock:
            if self._index is None or self._index.ntotal == 0:
                return []
            q = _unit_vector(query_vector, self._index.d).reshape(1, -1)
            k = min(int(top_k), int(self._index.ntotal))
            if k <= 0:
                return []
            D, I = self._index.search(q, k)
            out = []
            for j in range(k):
                idx = int(I[0][j])
                if 0 <= idx < len(self._entries):
                    out.append((dict(self._entries[idx]), float(D[0][j])))
            return out

    @staticmethod
    def _is_alive(entry):
        """条目对应的文件是否仍存在（搜索时避免返回已删除照片）。"""
        try:
            return os.path.exists(entry.get("path", "") or "")
        except (OSError, TypeError, ValueError):
            return False

    def image_vector(self, image_path, encoder, cancelled=None):
        """Reuse the persisted vector for indexed content or cache 16 external queries."""
        check_cancelled(cancelled)
        path = _norm(image_path)
        md5 = cached_md5(path)
        if hasattr(encoder, "model_name"):
            self._check_encoder_names(encoder)
            signature = (encoder.model_name, encoder.pretrained, encoder.version)
        else:
            model = encoder.model_info()
            self.check_model(model)
            signature = tuple(model.get(k) for k in (
                "model_name", "pretrained", "embedding_dimension", "model_version"))
        key = (signature, md5)
        with self._lock:
            for entry in self._entries:
                if entry["md5"] == md5:
                    return self._index.reconstruct(entry["id"])
            if key in self._reference_cache:
                self._reference_cache.move_to_end(key)
                return self._reference_cache[key].copy()
        model_info = encoder.model_info()
        self.check_model(model_info)
        check_cancelled(cancelled)
        vector = _unit_vector(encoder.encode(path), model_info["embedding_dimension"])
        with self._lock:
            self._reference_cache[key] = vector
            self._reference_cache.move_to_end(key)
            while len(self._reference_cache) > 16:
                self._reference_cache.popitem(last=False)
        return vector.copy()

    def ranked_photos(self, vector):
        """Take one consistent ranked snapshot, including exact-copy paths."""
        with self._lock:
            ranked = self.search(vector, self.count())
            scores = {e["md5"]: score for e, score in ranked}
            aliases = [(dict(e), scores[e["md5"]]) for e in self._aliases.values()
                       if e["md5"] in scores]
        return ranked + aliases

    def search_by_image(self, image_path, encoder, top_k=20):
        """以图搜图：编码查询图 → 索引检索（排除自身路径与已删除文件）。"""
        if not self.count() or top_k <= 0:
            return []
        vec = self.image_vector(image_path, encoder)
        qpath = _norm(image_path)
        results = []
        for entry, sim in self.search(vec, top_k=top_k + 1):
            if entry["path"] == qpath or not self._matches_disk(entry):
                continue
            results.append({
                "photo_id": entry["id"],
                "path": entry["path"],
                "similarity": round(sim, 4),
            })
            if len(results) >= top_k:
                break
        return results

    def search_by_text(self, query_text, encoder, top_k=20):
        """自然语言搜索：文本 embedding（与图像同一 CLIP 空间）→ 索引检索。

        中文查询先扩展成英文提示词（CLIP 文本塔对中文几乎无效，见 query.py）；
        也接受 str 列表（调用方已自行扩展时直接使用）。
        """
        if isinstance(query_text, (list, tuple)):
            texts = [str(t) for t in query_text]
        else:
            texts = expand_queries(query_text)
        return self.search_by_texts(texts, encoder, top_k=top_k)

    def search_by_texts(self, texts, encoder, top_k=20):
        """多查询文本检索：逐变体编码后按「每张照片的最大相似度」融合排序。

        用于中文查询（原文 + 英文提示词取长补短）；单变体时与旧行为一致。
        """
        items = [str(t).strip() for t in (texts or []) if str(t or "").strip()]
        if not items or self._index is None or self._index.ntotal == 0:
            return []
        # 建索引时已校验模型；查询也必须校验，避免进程内切换模型后
        # 用不同 embedding 空间静默返回看似正常但实际错误的结果。
        if self._model is not None:
            self.check_model(encoder.model_info())
        vecs = np.asarray(encoder.encode_text(items), dtype=np.float32)
        if vecs.ndim == 1:
            vecs = vecs.reshape(1, -1)
        best = {}
        for vec in vecs:
            for entry, sim in self.search(vec, top_k=top_k):
                if not self._is_alive(entry):
                    continue
                pid = entry["id"]
                prev = best.get(pid)
                if prev is None or sim > prev[1]:
                    best[pid] = (entry, float(sim))
        ranked = sorted(best.values(), key=lambda x: -x[1])
        return [{"photo_id": entry["id"], "path": entry["path"],
                 "similarity": round(float(sim), 4)}
                for entry, sim in ranked[:max(1, int(top_k))]]


# 模块级单例
_index_instance = None
_index_lock = threading.Lock()


def get_index(cache_dir=None, force_new=False):
    global _index_instance
    if force_new or cache_dir is not None:
        return VisualSearchIndex(cache_dir=cache_dir)
    if _index_instance is None:
        with _index_lock:
            if _index_instance is None:
                _index_instance = VisualSearchIndex()
    return _index_instance


def reset_index():
    global _index_instance
    with _index_lock:
        _index_instance = None


def default_cache_dir():
    """默认索引缓存目录（项目 cache/visual_search）。"""
    return _DEFAULT_DIR


def read_index_status(cache_dir=None, photos_dir=None):
    """只读索引状态（设置页状态行用）：不加载模型、不加载 faiss。

    返回 {state, exists, indexed, photos_total, model_name, pretrained,
          dimension, updated_at}；state ∈ missing/incomplete/corrupt/mismatch/ready
    """
    d = Path(cache_dir) if cache_dir else Path(_DEFAULT_DIR)
    index_file = d / "index.faiss"
    meta_file = d / "metadata.json"
    photos = Path(photos_dir) if photos_dir else (
        _ROOT / "photos")
    status = {
        "state": "missing", "exists": False, "indexed": 0, "photos_total": 0,
        "model_name": "", "pretrained": "", "dimension": 0,
        "updated_at": None, "stale": 0,
    }
    if photos.is_dir():
        try:
            status["photos_total"] = sum(
                1 for n in os.listdir(photos)
                if os.path.splitext(n)[1].lower() in _PHOTO_EXTS)
        except OSError:
            pass
    has_index = index_file.is_file()
    has_meta = meta_file.is_file()
    if not (has_index and has_meta):
        status["state"] = "incomplete" if (has_index or has_meta) else "missing"
        return status
    try:
        with open(meta_file, "r", encoding="utf-8") as fh:
            meta = json.load(fh)
    except (OSError, ValueError):
        status["state"] = "corrupt"
        return status
    entries = meta.get("entries") or []
    model = meta.get("model") or {}
    # stale：索引里指向已删除文件的条目数（只 stat，不加载 faiss）
    stale = sum(1 for e in entries
                if not os.path.exists(str((e or {}).get("path") or "")))
    status.update({
        "exists": True,
        "indexed": len(entries),
        "stale": stale,
        "model_name": model.get("model_name") or "",
        "pretrained": model.get("pretrained") or "",
        "dimension": int(model.get("embedding_dimension") or 0),
        "updated_at": index_file.stat().st_mtime,
        "state": "ready",
    })
    try:
        from core.visual_search.embedding import (
            DEFAULT_MODEL_NAME, DEFAULT_PRETRAINED)
    except Exception:
        return status
    if (status["model_name"] and status["model_name"] != DEFAULT_MODEL_NAME) or (
            status["pretrained"]
            and status["pretrained"] != DEFAULT_PRETRAINED):
        status["state"] = "mismatch"
    return status


def clear_index_files(cache_dir=None):
    """删除索引缓存文件（重建用，不动照片与角色数据）。返回删除数量。"""
    d = Path(cache_dir) if cache_dir else Path(_DEFAULT_DIR)
    removed = 0
    if not d.is_dir():
        return 0
    targets = [d / "index.faiss", d / "metadata.json"]
    try:
        targets += list(d.glob(".index_tmp_*")) + list(d.glob(".meta_tmp_*"))
    except OSError:
        pass
    for p in targets:
        try:
            if p.is_file():
                p.unlink()
                removed += 1
        except OSError:
            pass
    return removed
