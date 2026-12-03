"""Moments feature tests use temporary files and never touch the real library."""

import hashlib
import os
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QThread
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication

from core.moments import (
    MomentStore, capture_datetime, discover_photos, suggest_groups,
    summarize_context,
)
from ui.moments_page import MomentsPage, _SuggestionWorker


def make_image(path, taken=None, color=(90, 130, 180)):
    image = Image.new("RGB", (48, 36), color)
    if taken:
        exif = Image.Exif()
        exif[36867] = taken.strftime("%Y:%m:%d %H:%M:%S")
        image.save(path, exif=exif)
    else:
        image.save(path)
    return str(path)


class MomentStoreTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = MomentStore(self.root / "moments.sqlite")
        self.photo_a = make_image(self.root / "猫 A.jpg")
        self.photo_b = make_image(self.root / "furry_b.png", color=(180, 90, 130))

    def tearDown(self):
        self.temp.cleanup()

    def test_create_get_and_deduplicate_assets(self):
        moment_id = self.store.create(
            "第一次见面", assets=[self.photo_a, self.photo_a, self.photo_b],
            mood="开心", mood_intensity=8, location="上海",
            atmosphere="热闹", note="第一次见到这个角色。",
            event_start="2026-10-14T13:20:00",
            event_end="2026-10-14T17:40:00")
        row = self.store.get(moment_id)
        self.assertEqual(row["title"], "第一次见面")
        self.assertEqual(row["mood"], "开心")
        self.assertEqual(row["mood_intensity"], 8)
        self.assertEqual(row["asset_count"], 2)
        self.assertEqual([a["position"] for a in row["assets"]], [0, 1])

    def test_update_and_persist_after_reopen(self):
        moment_id = self.store.create("旧标题", assets=[self.photo_a])
        self.store.update(
            moment_id, title="新标题", mood="满足", mood_intensity=99,
            assets=[self.photo_b])
        reopened = MomentStore(self.root / "moments.sqlite")
        row = reopened.get(moment_id)
        self.assertEqual(row["title"], "新标题")
        self.assertEqual(row["mood_intensity"], 10)
        self.assertEqual(row["assets"][0]["asset_path"], self.photo_b.replace("\\", "/"))

    def test_delete_never_deletes_original_photo(self):
        before = Path(self.photo_a).read_bytes()
        digest = hashlib.sha256(before).hexdigest()
        moment_id = self.store.create("可删除记录", assets=[self.photo_a])
        self.assertTrue(self.store.delete(moment_id))
        self.assertIsNone(self.store.get(moment_id))
        self.assertTrue(Path(self.photo_a).is_file())
        self.assertEqual(hashlib.sha256(Path(self.photo_a).read_bytes()).hexdigest(), digest)

    def test_search_all_metadata_and_asset_name(self):
        first = self.store.create(
            "上海兽展", assets=[self.photo_a], mood="兴奋", location="上海",
            atmosphere="舞台灯光", note="见到了蓝色角色")
        self.store.create("安静的一天", assets=[self.photo_b], mood="平静")
        for query in ("兽展", "兴奋", "上海", "灯光", "蓝色", "猫 A"):
            self.assertEqual(self.store.list(query=query)[0]["id"], first, query)
        self.assertEqual(len(self.store.list(mood="平静")), 1)

    def test_assigned_paths_and_moods(self):
        self.store.create("A", assets=[self.photo_a], mood="开心")
        self.store.create("B", assets=[self.photo_b], mood="开心")
        self.assertEqual(len(self.store.assigned_paths()), 2)
        self.assertEqual(self.store.moods(), ["开心"])
        self.assertEqual(self.store.count(), 2)

    def test_validation_rejects_blank_title_and_unknown_update(self):
        with self.assertRaises(ValueError):
            self.store.create("  ")
        with self.assertRaises(KeyError):
            self.store.update("missing", mood="开心")


class MomentSuggestionTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_exif_groups_and_exclusion(self):
        a = make_image(self.root / "a.jpg", datetime(2026, 10, 14, 10, 0))
        b = make_image(self.root / "b.jpg", datetime(2026, 10, 14, 10, 40))
        c = make_image(self.root / "c.jpg", datetime(2026, 10, 14, 16, 0))
        d = make_image(self.root / "d.jpg", datetime(2026, 10, 14, 16, 30))
        groups = suggest_groups([a, b, c, d], max_gap_minutes=90)
        self.assertEqual([len(g["assets"]) for g in groups], [2, 2])
        self.assertEqual(groups[0]["event_start"], "2026-10-14T10:00:00")
        groups = suggest_groups([a, b, c, d], excluded={a}, max_gap_minutes=90)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["assets"], [c.replace("\\", "/"), d.replace("\\", "/")])

    def test_filename_time_then_mtime_fallback(self):
        named = self.root / "IMG_20261014_132045.jpg"
        make_image(named)
        self.assertEqual(capture_datetime(named), datetime(2026, 10, 14, 13, 20, 45))
        broken = self.root / "broken.jpg"
        broken.write_bytes(b"not-an-image")
        stamp = datetime(2025, 5, 6, 7, 8, 9).timestamp()
        os.utime(broken, (stamp, stamp))
        self.assertEqual(capture_datetime(broken).strftime("%Y-%m-%d %H:%M:%S"),
                         "2025-05-06 07:08:09")

    def test_discovery_is_recursive_and_ignores_non_images(self):
        nested = self.root / "nested"
        nested.mkdir()
        image = make_image(nested / "图像.webp")
        (nested / "notes.txt").write_text("ignore", encoding="utf-8")
        self.assertEqual(discover_photos(self.root), [image.replace("\\", "/")])

    def test_discovery_honors_cancellation_during_walk(self):
        make_image(self.root / "first.jpg")
        calls = []

        def cancelled():
            calls.append(1)
            return True

        self.assertEqual(discover_photos(self.root, cancelled=cancelled), [])
        self.assertGreaterEqual(len(calls), 1)

    def test_cancelled_scan_returns_without_results(self):
        paths = [make_image(self.root / f"{i}.jpg") for i in range(3)]
        calls = []

        def cancelled():
            calls.append(1)
            return True

        self.assertEqual(suggest_groups(paths, cancelled=cancelled), [])
        self.assertEqual(len(calls), 1)

    def test_context_reuses_roles_and_analysis_cache_read_only(self):
        import json
        import sqlite3

        photo = make_image(self.root / "role.jpg")
        db_path = self.root / "identity.sqlite"
        with sqlite3.connect(db_path) as conn:
            conn.executescript("""
                CREATE TABLE identity_group (
                    id TEXT PRIMARY KEY, name TEXT, type TEXT,
                    created_at TEXT
                );
                CREATE TABLE identity_image (
                    image_path TEXT, group_id TEXT
                );
            """)
            conn.execute(
                "INSERT INTO identity_group VALUES (?,?,?,?)",
                ("role-1", "蓝爪", "fursuit_character", "2026-01-01"))
            conn.execute(
                "INSERT INTO identity_image VALUES (?,?)",
                (photo.replace("\\", "/"), "role-1"))
        cache_path = self.root / "analysis.json"
        cache_path.write_text(json.dumps({photo.replace("\\", "/"): {
            "layer1": {"label_cn": "兽装照片"}
        }}, ensure_ascii=False), encoding="utf-8")
        before = hashlib.sha256(db_path.read_bytes()).hexdigest()
        context = summarize_context(
            [photo], identity_db_path=db_path, analysis_cache_path=cache_path)
        self.assertEqual(context["roles"], ["蓝爪"])
        self.assertEqual(context["categories"], [("兽装照片", 1)])
        self.assertEqual(context["analyzed"], 1)
        self.assertEqual(hashlib.sha256(db_path.read_bytes()).hexdigest(), before)

    def test_production_suggestion_worker_returns_groups(self):
        make_image(self.root / "a.jpg", datetime(2026, 10, 14, 10, 0))
        make_image(self.root / "b.jpg", datetime(2026, 10, 14, 10, 20))
        worker = _SuggestionWorker(self.root, set(), gap_minutes=60)
        done, failed = QSignalSpy(worker.done), QSignalSpy(worker.failed)
        worker.start()
        self.assertTrue(worker.wait(3000))
        self.assertEqual(failed.count(), 0)
        self.assertEqual(done.count(), 1)
        self.assertEqual(len(done.at(0)[0]), 1)
        self.assertEqual(len(done.at(0)[0][0]["assets"]), 2)


class MomentsPageTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = MomentStore(self.root / "moments.sqlite")
        self.first = self.store.create(
            "温暖的下午", mood="温暖", location="家里",
            event_start="2026-10-14T15:00:00")
        self.store.create("夜晚散步", mood="平静", event_start="2026-10-14T20:00:00")
        self.page = MomentsPage(store=self.store, photo_root=self.root)

    def tearDown(self):
        self.page.shutdown_worker()
        self.page.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def test_refresh_filter_and_select(self):
        self.page.refresh(select_id=self.first)
        self.assertEqual(self.page.timeline.count(), 2)
        self.assertEqual(self.page._current_id, self.first)
        self.assertEqual(self.page.detail_title.text(), "温暖的下午")
        self.page.search_edit.setText("散步")
        self.app.processEvents()
        self.assertEqual(self.page.timeline.count(), 1)
        self.assertEqual(self.page.detail_title.text(), "夜晚散步")

    def test_mood_filter(self):
        self.page.refresh()
        index = self.page.mood_filter.findData("温暖")
        self.page.mood_filter.setCurrentIndex(index)
        self.app.processEvents()
        self.assertEqual(self.page.timeline.count(), 1)
        self.assertIn("温暖的下午", self.page.timeline.item(0).text())

    def test_refresh_recovers_from_store_error(self):
        class BrokenStore:
            def moods(self):
                raise OSError("database unavailable")

        page = MomentsPage(store=BrokenStore(), photo_root=self.root)
        try:
            page.refresh()
            self.assertIn("无法读取", page.detail_title.text())
            self.assertIn("database unavailable", page.status.text())
        finally:
            page.deleteLater()

    def test_shutdown_resets_page_when_workers_are_stopped(self):
        self.assertTrue(self.page.shutdown_worker())
        self.assertFalse(self.page._closing)

    def test_shutdown_timeout_keeps_running_worker_reference(self):
        class BlockedWorker(QThread):
            def __init__(self):
                super().__init__()
                self.entered = threading.Event()
                self.release = threading.Event()

            def run(self):
                self.entered.set()
                self.release.wait(5)

        worker = BlockedWorker()
        self.page._suggest_worker = worker
        worker.start()
        self.assertTrue(worker.entered.wait(2))
        try:
            self.assertFalse(self.page.shutdown_worker(timeout_ms=1))
            self.assertIs(self.page._suggest_worker, worker)
            self.assertTrue(worker.isRunning())
            self.assertTrue(worker.isInterruptionRequested())
        finally:
            worker.release.set()
            self.assertTrue(worker.wait(2000))
        self.assertTrue(self.page.shutdown_worker(timeout_ms=1))
        self.assertIsNone(self.page._suggest_worker)


if __name__ == "__main__":
    unittest.main()

