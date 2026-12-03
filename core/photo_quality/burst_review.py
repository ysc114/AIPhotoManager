"""Technical recommendations for photos already grouped by visual similarity."""

import os

import numpy as np
from PIL import Image, ImageOps

from .technical import exposure_score, sharpness_score


def _signature(path):
    stat = os.stat(path)
    return stat.st_size, stat.st_mtime_ns


def _measure(path):
    with Image.open(path) as source:
        pixels = source.width * source.height
        source.draft("RGB", (640, 640))
        preview = ImageOps.exif_transpose(source)
        preview.thumbnail((640, 640), Image.Resampling.LANCZOS)
        gray = preview.convert("L")
    luminance = np.asarray(gray)
    return {
        "sharpness": sharpness_score(gray),
        "exposure": exposure_score(gray),
        "clipping": float(np.mean(luminance >= 250)),
        "pixels": pixels,
    }


def rank_group(photos, exact=False, *, checkpoint, progress):
    """Score readable, unchanged members. For identical files show all as equivalent."""
    measured, unavailable = [], []
    for position, photo in enumerate(photos, 1):
        checkpoint()
        path = photo["path"]
        try:
            expected = photo["size"], photo["mtime_ns"]
            if _signature(path) != expected:
                raise ValueError("照片已变更")
            metrics = _measure(path)
            if _signature(path) != expected:
                raise ValueError("照片已变更")
        except (OSError, ValueError, Image.DecompressionBombError):
            unavailable.append(path)
        else:
            measured.append(dict(metrics, path=path))
        progress(position, len(photos))
    checkpoint()
    if exact or len(measured) < 2:
        return {"photos": measured, "best": None, "reasons": [],
                "unavailable": unavailable, "exact": exact}

    largest = max(row["pixels"] for row in measured)
    for row in measured:
        # Focus dominates. Exposure has a small weight for stage and night photos.
        row["score"] = (
            0.65 * row["sharpness"] + 0.10 * row["exposure"]
            + 0.15 * (1 - row["clipping"]) + 0.10 * (row["pixels"] / largest)
        )
    measured.sort(key=lambda row: (-row["score"], -row["pixels"], row["path"]))
    first, second = measured[:2]
    reasons = []
    if first["sharpness"] - second["sharpness"] >= 0.02:
        reasons.append("更清晰")
    if second["clipping"] - first["clipping"] >= 0.02:
        reasons.append("高光溢出更少")
    if first["pixels"] > second["pixels"]:
        reasons.append("分辨率更高")
    if first["exposure"] - second["exposure"] >= 0.05:
        reasons.append("曝光更均衡")
    best = first["path"] if first["score"] - second["score"] >= 0.01 else None
    return {"photos": measured, "best": best, "reasons": reasons if best else [],
            "unavailable": unavailable, "exact": False}
