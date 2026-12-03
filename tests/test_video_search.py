"""Search and timestamp playback over real OpenCV-extracted test clips."""

import hashlib
import os
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
import pytest
from PIL import Image

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QPushButton

from core.video_frames import extract_video_frames, iter_searchable_frames
from core.visual_search.index import VisualSearchCancelled, VisualSearchIndex
from core.visual_search.video_search import search_video_moments
from ui.video_search_tab import VideoSearchTab, play_moment


class ColorEncoder:
    def __init__(self):
        self.calls = 0

    def model_info(self):
        return {"model_name": "fixture", "pretrained": "fixture",
                "embedding_dimension": 2, "model_version": "1"}

    def encode_batch(self, paths, progress_cb):
        vectors = []
        for i, name in enumerate(paths, 1):
            with Image.open(name) as image:
                color = image.convert("RGB").getpixel((20, 20))
            vectors.append(np.array([color[0], color[2]], dtype=np.float32))
            self.calls += 1
            progress_cb(i, len(paths))
        return vectors

    def encode_text(self, texts):
        return np.tile(np.array([1, 0], dtype=np.float32), (len(texts), 1))


@pytest.fixture
def clip(tmp_path):
    source = tmp_path / "兽展场景.avi"
    writer = cv2.VideoWriter(str(source), cv2.VideoWriter_fourcc(*"MJPG"), 10, (64, 48))
    if not writer.isOpened():
        pytest.skip("OpenCV MJPG encoding unavailable")
    for i in range(70):
        color = (20, 20, 230) if 20 <= i < 40 else (230, 20, 20)
        writer.write(np.full((48, 64, 3), color, np.uint8))
    writer.release()
    photos = tmp_path / "photos"
    manifest = tmp_path / "cache" / "video_frames.json"
    before = hashlib.sha256(source.read_bytes()).digest()
    extract_video_frames(source, 1, photos, manifest)
    assert hashlib.sha256(source.read_bytes()).digest() == before
    return source, photos, manifest


def test_extract_search_and_reuse_after_restart(clip, tmp_path):
    source, photos, manifest = clip
    encoder = ColorEncoder()
    index = VisualSearchIndex(tmp_path / "index")
    before = hashlib.sha256(source.read_bytes()).digest()
    options = dict(manifest=manifest, photos_dir=photos, index=index, encoder=encoder)
    result = search_video_moments("红色舞台", **options)
    assert result["frames"] == 7
    first = result["hits"][0]
    assert first["source"] == source.as_posix()
    assert first["time_ms"] == 2000
    assert Path(first["frame"]).is_file()
    # 2/3 seconds depict the same red scene. The nearby blue scene is distinct.
    assert [hit["time_ms"] for hit in result["hits"]] == [2000, 0, 4000]
    assert 0 < encoder.calls < 7
    initial_calls = encoder.calls
    options["index"] = VisualSearchIndex(index.dir)
    assert search_video_moments("红色舞台", **options) == result
    assert encoder.calls == initial_calls
    assert hashlib.sha256(source.read_bytes()).digest() == before


def test_changed_source_or_cancelled_walk(clip):
    source, photos, manifest = clip
    with pytest.raises(VisualSearchCancelled):
        search_video_moments("舞台", manifest=manifest, photos_dir=photos,
                             cancelled=lambda: True)
    with source.open("ab") as stream:
        stream.write(b"changed")
    assert not list(iter_searchable_frames(manifest, photos))
    assert search_video_moments("舞台", manifest=manifest, photos_dir=photos)["frames"] == 0


def test_scene_changes_add_short_scenes_and_keep_periodic_samples(clip):
    source, photos, manifest = clip
    normal = extract_video_frames(source, 5, photos, manifest)
    scene = extract_video_frames(source, 5, photos, manifest, scene_changes=True)
    assert len(normal["frames"]) == 2
    assert len(scene["frames"]) == 4
    assert {int(Path(path).stem.rsplit("_", 1)[1]) for path in scene["frames"]} == {
        0, 2000, 4000, 5000}
    again = extract_video_frames(source, 5, photos, manifest, scene_changes=True)
    assert again["skipped"]
    assert again["frames"] == scene["frames"]


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_result_displays_timestamp_and_routes_actions(app, clip):
    source, photos, _ = clip
    frame = next(photos.glob("*.jpg"))
    tab = VideoSearchTab(lambda *_args: None)
    tab.render([dict(source=source.as_posix(), frame=frame.as_posix(), time_ms=2350, score=0.9)])
    assert "00:00:02.350" in tab.hits.item(0).text()
    opened = []
    tab.frame_requested.connect(opened.append)
    tab.frame.click()
    assert opened == [frame.as_posix()]
    requested = []
    tab.extract_requested.connect(lambda: requested.append(True))
    next(button for button in tab.findChildren(QPushButton)
         if button.text() == "选择视频抽帧").click()
    assert requested == [True]
    with patch("ui.video_search_tab.play_moment") as play:
        tab.play.click()
    play.assert_called_once_with(source.as_posix(), 2350, tab)
    tab.close()


def test_player_seeks_with_real_local_video(app, clip):
    pytest.importorskip("PySide6.QtMultimedia")
    from PySide6.QtMultimedia import QMediaPlayer
    from PySide6.QtWidgets import QDialog

    source, _, _ = clip
    parent = VideoSearchTab(lambda *_args: None)
    observed = {}
    timer = QTimer(parent)
    timer.setInterval(25)

    def inspect():
        dialog = parent.findChild(QDialog)
        player = dialog.findChild(QMediaPlayer) if dialog else None
        if player and (player.position() >= 1950 or player.error() != QMediaPlayer.Error.NoError):
            observed.update(position=player.position(), error=player.errorString())
            dialog.accept()

    timer.timeout.connect(inspect)
    timer.start()
    timeout = QTimer(parent)
    timeout.setSingleShot(True)
    timeout.timeout.connect(lambda: parent.findChild(QDialog).reject())
    timeout.start(6000)
    try:
        play_moment(source.as_posix(), 2000, parent)
    finally:
        timer.stop()
        timeout.stop()
        parent.close()
    assert observed.get("position", 0) >= 1950, observed
