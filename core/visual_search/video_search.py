"""Local video-moment search over the library's existing extracted frames."""

from collections import defaultdict
from pathlib import Path

import numpy as np

from core.video_frames import DEFAULT_MANIFEST, iter_searchable_frames
from core.visual_search import expand_queries, get_encoder, get_index
from core.visual_search.index import _unit_vector, check_cancelled
from core.visual_search.search import default_photos_dir

_REPEAT_WINDOW_MS = 4000
_REPEAT_SIMILARITY = 0.97


def search_video_moments(query, *, manifest=DEFAULT_MANIFEST, photos_dir=None, index=None,
                         encoder=None, cancelled=None, progress=None, limit=60):
    if limit < 1:
        raise ValueError("结果数量上限必须大于零。")
    texts = expand_queries(query)
    if not texts:
        raise ValueError("请输入想找的视频画面。")
    lookup = {}
    if progress:
        progress("正在读取本地抽帧记录", 0, 0)
    frames = iter_searchable_frames(manifest, photos_dir or default_photos_dir(),
                                    checkpoint=lambda: check_cancelled(cancelled))
    for frame, source, timestamp in frames:
        lookup[frame] = (source, timestamp)
    if not lookup:
        return {"hits": [], "frames": 0, "failed": 0}

    check_cancelled(cancelled)
    index = index if index is not None else get_index()
    encoder = encoder if encoder is not None else get_encoder()

    def index_progress(done, total):
        if progress:
            progress("正在索引视频画面", done, total)

    stats = index.add_images(lookup, encoder, progress_cb=index_progress, cancelled=cancelled)
    if index.load_error:
        raise RuntimeError(f"视觉索引无法恢复：{index.load_error}")
    entries, vectors = index.vectors_for_paths(lookup)
    available = []
    for i, row in enumerate(entries):
        check_cancelled(cancelled)
        try:
            stat = Path(row["path"]).stat()
        except OSError:
            continue
        if (stat.st_size, stat.st_mtime_ns) == (row["size"], row["mtime_ns"]):
            available.append(i)
    if not available:
        return {"hits": [], "frames": len(lookup), "failed": stats["failed"]}

    if progress:
        progress("正在查找视频画面", 0, 0)
    index.check_model(encoder.model_info())
    check_cancelled(cancelled)
    query_vectors = np.stack([_unit_vector(vector, vectors.shape[1])
                              for vector in encoder.encode_text(texts)])
    scores = (vectors[available] @ query_vectors.T).max(axis=1)
    ranked = sorted(zip(available, scores),
                    key=lambda item: (-item[1], lookup[entries[item[0]]["path"]][1],
                                      entries[item[0]]["path"]))

    hits = []
    by_source = defaultdict(list)
    for row, score in ranked:
        check_cancelled(cancelled)
        frame = entries[row]["path"]
        source, timestamp = lookup[frame]
        nearby = by_source[source]
        if any(abs(ms - timestamp) < _REPEAT_WINDOW_MS
               and float(vectors[row] @ vectors[prior_row]) >= _REPEAT_SIMILARITY
               for ms, prior_row in nearby):
            continue
        nearby.append((timestamp, row))
        hits.append({"frame": frame, "source": source, "time_ms": timestamp,
                     "score": max(-1.0, min(1.0, float(score)))})
        if len(hits) >= limit:
            break
    return {"hits": hits, "frames": len(lookup), "failed": stats["failed"]}
