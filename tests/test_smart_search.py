"""Smart Search regression tests using real FAISS, temporary photos and SQLite."""

import hashlib
import os
import sqlite3
import threading
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication

from core.visual_search.embedding import ClipImageEncoder
from core.visual_search.index import VisualSearchIndex
from core.visual_search.similarity_groups import SimilarityReviews, find_groups
from core.visual_search.similarity_service import PhotoFilters, PhotoMetadata, SimilarityService
from ui.smart_search_page import SmartSearchPage


class Encoder:
    def __init__(self):
        self.calls = []

    def model_info(self):
        return dict(model_name="fake", pretrained="fixture", embedding_dimension=2, model_version="1")

    def encode(self, path):
        name = Path(path).stem
        self.calls.append(name)
        return np.array({"cat": [10, 0], "cat2": [9, 1], "night": [0, 8]}.get(name, [3, 4]))

    def encode_batch(self, paths, progress_cb):
        result = []
        for i, path in enumerate(paths, 1):
            result.append(self.encode(path))
            progress_cb(i, len(paths))
        return result


def make_photo(path, seconds, shift=0, hour=10):
    image = Image.new("RGB", (80, 64), "black")
    draw = ImageDraw.Draw(image)
    draw.rectangle((10 + shift, 15, 40 + shift, 40), fill="orange")
    exif = Image.Exif()
    exif[36867] = f"2026:11:27 {hour:02d}:00:{seconds:02d}"
    image.save(path, exif=exif)


@pytest.fixture
def library(tmp_path):
    root = tmp_path / "照片"
    root.mkdir()
    paths = {name: root / f"{name}.jpg" for name in ("cat", "cat2", "night", "副本")}
    make_photo(paths["cat"], 0)
    make_photo(paths["cat2"], 3, 1)
    make_photo(paths["night"], 0, 10, hour=22)
    paths["副本"].write_bytes(paths["cat"].read_bytes())
    db = tmp_path / "identity # readonly.sqlite"
    with sqlite3.connect(db) as conn:
        conn.executescript(
            """CREATE TABLE identity_group (id TEXT,name TEXT,type TEXT,created_at TEXT);
               CREATE TABLE identity_image (image_path TEXT,group_id TEXT,detection_index INT);
               CREATE TABLE favorite_image (image_path TEXT PRIMARY KEY);
               INSERT INTO identity_group VALUES ('r','蓝爪','fursuit_character','2026-11-01');
               INSERT INTO identity_group VALUES ('p','小王','real_person','2026-11-01');"""
        )
        cat = paths["cat2"].as_posix()
        conn.executemany("INSERT INTO identity_image VALUES (?,?,?)",
                         [(cat, "r", 0), (cat, "r", 1), (cat, "p", 2)])
        conn.execute("INSERT INTO favorite_image VALUES (?)", (cat,))
    encoder = Encoder()
    index = VisualSearchIndex(tmp_path / "检索缓存")
    metadata = PhotoMetadata(db)
    reviews = SimilarityReviews(tmp_path / "审阅.sqlite")
    service = SimilarityService(index=index, encoder=encoder, photos_dir=root,
                                metadata=metadata, reviews=reviews)
    return SimpleNamespace(paths=paths, db=db, encoder=encoder, index=index,
                           service=service, reviews=reviews)


def test_search_filters_detections_and_md5_alias_cache(library):
    ref = library.paths["cat"]
    before = hashlib.sha256(library.db.read_bytes()).digest()
    results = library.service.search(ref, PhotoFilters())["photos"]
    assert [Path(p["path"]).stem for p in results] == ["副本", "cat2"]
    assert results[0]["score"] == 1
    assert results[1]["score"] == pytest.approx(9 / np.sqrt(82))
    assert len(library.encoder.calls) == 3
    filters = PhotoFilters(0.90, 0.999, "r", date(2026, 11, 27), date(2026, 11, 27), True)
    for role in ("r", "p"):
        selected = library.service.search(ref, PhotoFilters(
            filters.minimum, filters.maximum, role, filters.start, filters.end, True))["photos"]
        assert [p["path"] for p in selected] == [library.paths["cat2"].as_posix()]
    assert not library.service.search(ref, PhotoFilters(role="r", favorite=False))["photos"]
    assert not library.service.search(ref, PhotoFilters(start=date(2026, 11, 28)))["photos"]
    assert len(library.encoder.calls) == 3
    assert hashlib.sha256(library.db.read_bytes()).digest() == before
    reopened = VisualSearchIndex(library.index.dir)
    assert len(reopened.photo_snapshot()[0]) == 4
    assert reopened.count() == 3


def test_incremental_replacement_deletion_and_copy_promotion(library):
    service, paths, encoder = library.service, library.paths, library.encoder
    service.search(paths["cat2"], PhotoFilters())
    encoder.calls.clear()
    paths["cat"].unlink()
    result = service.search(paths["cat2"], PhotoFilters())
    assert [Path(p["path"]).stem for p in result["photos"]] == ["副本"]
    assert not encoder.calls
    make_photo(paths["night"], 2, 14)
    new = paths["cat2"].with_name("new.jpg")
    make_photo(new, 9, 15)
    result = service.search(paths["cat2"], PhotoFilters())
    assert set(encoder.calls) == {"night", "new"}
    assert result["stats"]["new"] == 2
    entries, _ = VisualSearchIndex(library.index.dir).photo_snapshot()
    assert len(entries) == len({p["path"] for p in entries}) == 4


def test_index_recovery_rejects_mismatched_pair(library):
    library.service.search(library.paths["cat"], PhotoFilters())
    disk_index = Path(library.index.index_path)
    with disk_index.open("ab") as handle:
        handle.write(b"trailing corruption")
    reopened = VisualSearchIndex(library.index.dir)
    assert reopened.load_error
    library.service.index = reopened
    result = library.service.search(library.paths["cat"], PhotoFilters())
    assert result["stats"]["new"] == 3
    assert not VisualSearchIndex(reopened.dir).load_error


def test_review_adjust_ignore_restore_and_reopen(library):
    before = {name: path.read_bytes() for name, path in library.paths.items()}
    third_copy = library.paths["cat"].with_name("另一份.jpg")
    third_copy.write_bytes(before["cat"])
    groups = library.service.groups(0.86)["groups"]
    assert [g["kind"] for g in groups] == ["exact", "burst"]
    burst = groups[1]
    with pytest.raises(ValueError):
        library.reviews.save(burst, "confirmed", [burst["photos"][0]["path"]])
    selected = [p["path"] for p in burst["photos"]]
    library.reviews.save(burst, "confirmed", selected)
    exact = groups[0]
    kept = [p["path"] for p in exact["photos"] if p["path"] != third_copy.as_posix()]
    library.reviews.save(exact, "confirmed", kept)
    exact_reopened = next(g for g in library.service.groups(0.86)["groups"]
                          if g["kind"] == "exact")
    assert exact_reopened["selected"] == sorted(kept)
    library.reviews.save(exact_reopened, "ignored")
    library.service.reviews = SimilarityReviews(library.reviews.path)
    library.service.index = VisualSearchIndex(library.index.dir)
    again = library.service.groups(1.0)["groups"]
    assert {g["state"] for g in again} == {"confirmed", "ignored"}
    assert next(g["selected"] for g in again if g["kind"] == "burst") == sorted(selected)
    library.service.reviews.save(groups[0], "pending")
    assert library.service.groups(0.86)["groups"][0]["state"] == "pending"
    assert {name: path.read_bytes() for name, path in library.paths.items()} == before


def test_burst_priority_and_group_threshold_reject_transitive_links():
    photos = [dict(path=str(i), id=i, md5=str(i)) for i in range(3)]
    matrix = np.array([[1, 0], [.94, .341174], [.96, -.28]], dtype=np.float32)
    details = {"0": ("2026-11-27T10:00:00", 0), "1": ("2026-11-27T10:00:03", 1),
               "2": ("2026-11-27T10:23:00", 0)}
    results = find_groups(photos, matrix, details)
    assert [(g["kind"], {p["id"] for p in g["photos"]}) for g in results] == [
        ("burst", {0, 1})]


def test_group_recommendation_prefers_sharp_frame_and_skips_changed_files(library):
    sharp = library.paths["cat"]
    blurred = library.paths["night"]
    with Image.open(sharp) as image:
        image.filter(ImageFilter.GaussianBlur(4)).save(blurred)
    extra = library.paths["cat2"]
    group = {"kind": "burst", "photos": [
        {"path": path.as_posix(), "size": path.stat().st_size,
         "mtime_ns": path.stat().st_mtime_ns} for path in (sharp, blurred, extra)]}
    extra.write_bytes(b"changed")
    hashes = [path.read_bytes() for path in (sharp, blurred, extra)]
    result = library.service.recommend(group)
    assert result["best"] == sharp.as_posix()
    assert "更清晰" in result["reasons"]
    assert result["unavailable"] == [extra.as_posix()]
    assert hashes == [path.read_bytes() for path in (sharp, blurred, extra)]


def test_cuda_initialization_fallback_reuses_same_encoder():
    model = SimpleNamespace(visual=SimpleNamespace(output_dim=2), eval=lambda: None)
    devices = []
    def move(device):
        devices.append(device)
        if device == "cuda":
            raise RuntimeError("CUDA unavailable")
    model.to = move
    open_clip = SimpleNamespace(create_model_and_transforms=lambda *a, **kw: (model, None, None))
    with patch.dict("sys.modules", open_clip=open_clip):
        encoder = ClipImageEncoder(device="cuda")
        assert encoder.model_info()["device"] == "cpu"
        assert devices == ["cuda", "cpu"]


def test_openclip_vision_tower_can_read_dimension_from_config():
    model = SimpleNamespace(visual=SimpleNamespace(), eval=lambda: None, to=lambda device: None)
    open_clip = SimpleNamespace(
        create_model_and_transforms=lambda *args, **kwargs: (model, None, None),
        get_model_config=lambda name: {"embed_dim": 768},
    )
    with patch.dict("sys.modules", open_clip=open_clip):
        encoder = ClipImageEncoder(model_name="local-dir:test-snapshot", device="cpu")
        assert encoder.dim == 768
        assert encoder.is_loaded()


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _wait_for(page, condition):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if condition():
            return
        time.sleep(0.01)
    pytest.fail(page.status.text())


def test_page_search_runs_in_background_and_cancel_close_keeps_reference(app):
    ui_thread = threading.get_ident()
    entered, release = threading.Event(), threading.Event()
    observed = []
    service = SimpleNamespace(metadata=None, search=None)

    def search(reference, filters, cancelled, progress, limit):
        observed.append(threading.get_ident())
        entered.set()
        release.wait(5)
        return {"photos": [], "count": 0, "roles": [], "stats": {}}

    service.search = search
    page = SmartSearchPage(service)
    try:
        page.select_reference("cat.jpg")
        assert entered.wait(2)
        ticked = []
        QTimer.singleShot(0, lambda: ticked.append(True))
        _wait_for(page, lambda: ticked)
        assert observed[0] != ui_thread
        current = page._worker
        assert not page.shutdown_workers(1)
        assert page._worker is current
        release.set()
        _wait_for(page, lambda: page._worker is None)
        assert "已取消" in page.status.text()
    finally:
        release.set()
        assert page.shutdown_workers(5000)
        page.close()


def test_page_review_checkboxes_and_feedback(app, library):
    page = SmartSearchPage(library.service)
    try:
        with patch("ui.smart_search_page._thumb"):
            page.select_reference(library.paths["cat"].as_posix())
            _wait_for(page, lambda: page._worker is None)
            assert page.results.count() == 2
            page._find_groups()
            _wait_for(page, lambda: page._worker is None)
            assert page.group_list.count() == 2
            page.members.item(0).setCheckState(Qt.Unchecked)
            page.recommend_button.click()
            _wait_for(page, lambda: page._worker is None)
            assert "画质相同" in page.members.item(0).text()
            assert page.members.item(0).checkState() == Qt.Unchecked
            page._save_group("confirmed")
            assert "至少" in page.status.text()
            page.members.item(0).setCheckState(Qt.Checked)
            page._save_group("confirmed")
            _wait_for(page, lambda: page._worker is None)
            page.group_filter.setCurrentIndex(page.group_filter.findData("confirmed"))
            assert page.group_list.count() == 1
            assert page.members.count() == 2
    finally:
        assert page.shutdown_workers(5000)
        page.close()
