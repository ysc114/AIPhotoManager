"""Video search results and local playback at the matching timestamp."""

from pathlib import Path

from PySide6.QtCore import QSize, Qt, QUrl, Signal
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QPushButton, QSlider, QVBoxLayout, QWidget,
)


def format_time(milliseconds, *, show_fraction=False):
    seconds, fraction = divmod(max(0, milliseconds), 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    clock = f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{clock}.{fraction:03d}" if show_fraction and fraction else clock


class VideoSearchTab(QWidget):
    search_requested = Signal(str)
    extract_requested = Signal()
    frame_requested = Signal(str)
    playback_failed = Signal(str)

    def __init__(self, thumbnail):
        super().__init__()
        self._thumbnail = thumbnail
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText("描述要找的画面，例如「舞台上穿蓝色兽装的人」")
        self.go = QPushButton("搜索视频")
        self.go.clicked.connect(self._submit)
        self.query.returnPressed.connect(self._submit)
        row.addWidget(self.query, 1)
        row.addWidget(self.go)
        layout.addLayout(row)
        self.hits = QListWidget()
        self.hits.setIconSize(QSize(100, 68))
        self.hits.setUniformItemSizes(True)
        self.hits.itemDoubleClicked.connect(lambda _item: self._play())
        self.hits.currentItemChanged.connect(self._selection)
        layout.addWidget(self.hits, 1)
        buttons = QHBoxLayout()
        buttons.addWidget(QLabel("双击结果可播放命中的时间点。"), 1)
        extract = QPushButton("选择视频抽帧")
        self.frame = QPushButton("查看抽帧照片")
        self.play = QPushButton("播放该时刻")
        extract.clicked.connect(self.extract_requested)
        self.frame.clicked.connect(self._show_frame)
        self.play.clicked.connect(self._play)
        buttons.addWidget(extract)
        buttons.addWidget(self.frame)
        buttons.addWidget(self.play)
        layout.addLayout(buttons)
        self._selection(None)

    def _submit(self):
        self.search_requested.emit(self.query.text().strip())

    def _selection(self, current, _previous=None):
        self.frame.setEnabled(current is not None)
        self.play.setEnabled(current is not None)

    def render(self, hits):
        self.hits.clear()
        for hit in hits:
            item = QListWidgetItem(
                f"{Path(hit['source']).name}  ·  {format_time(hit['time_ms'], show_fraction=True)}"
                f"  ·  {hit['score']:.1%}")
            item.setToolTip(hit["source"])
            item.setData(Qt.UserRole, hit)
            item.setSizeHint(QSize(0, 72))
            self.hits.addItem(item)
            self._thumbnail(item, hit["frame"])
        if self.hits.count():
            self.hits.setCurrentRow(0)

    def _show_frame(self):
        item = self.hits.currentItem()
        if item is not None:
            self.frame_requested.emit(item.data(Qt.UserRole)["frame"])

    def _play(self):
        item = self.hits.currentItem()
        if item is None:
            return
        hit = item.data(Qt.UserRole)
        try:
            play_moment(hit["source"], hit["time_ms"], self)
        except (OSError, ImportError, RuntimeError) as exc:
            self.playback_failed.emit(f"无法播放原视频 · {exc}")


def play_moment(path, timestamp, parent):
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
    from PySide6.QtMultimediaWidgets import QVideoWidget

    if not Path(path).is_file():
        raise FileNotFoundError("视频已移动或不可访问")
    dialog = QDialog(parent)
    dialog.resize(850, 525)
    dialog.setWindowTitle(f"{Path(path).name} · {format_time(timestamp, show_fraction=True)}")
    layout = QVBoxLayout(dialog)
    player = QMediaPlayer(dialog)
    audio = QAudioOutput(dialog)
    player.setAudioOutput(audio)
    view = QVideoWidget(dialog)
    player.setVideoOutput(view)
    layout.addWidget(view, 1)
    status = QLabel("正在打开本地视频…")
    status.setWordWrap(True)
    status.setTextFormat(Qt.PlainText)
    layout.addWidget(status)
    controls = QHBoxLayout()
    toggle = QPushButton("播放 / 暂停")
    slider = QSlider(Qt.Horizontal)
    slider.setRange(0, 0)
    clock = QLabel(format_time(timestamp))
    controls.addWidget(toggle)
    controls.addWidget(slider, 1)
    controls.addWidget(clock)
    layout.addLayout(controls)
    pending = True

    def seek_when_ready(*_args):
        nonlocal pending
        if pending and player.isSeekable() and player.duration() > 0:
            pending = False
            player.setPosition(min(timestamp, player.duration()))
            player.play()
            status.clear()

    def media_status(value):
        seek_when_ready()
        if value in (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia):
            if pending and not player.isSeekable():
                status.setText("此格式暂不支持跳转，可尝试从头播放。")
        elif value == QMediaPlayer.MediaStatus.InvalidMedia:
            status.setText(player.errorString() or "当前视频格式无法播放。")

    def toggle_play():
        if player.isPlaying():
            player.pause()
        else:
            player.play()

    def update_position(position):
        clock.setText(format_time(position))
        if not slider.isSliderDown():
            slider.setValue(position // 1000)

    player.durationChanged.connect(lambda duration: slider.setMaximum(duration // 1000))
    player.durationChanged.connect(seek_when_ready)
    player.seekableChanged.connect(seek_when_ready)
    player.mediaStatusChanged.connect(media_status)
    player.errorOccurred.connect(lambda _error, message: status.setText(message or "视频播放失败。"))
    player.positionChanged.connect(update_position)
    slider.sliderMoved.connect(lambda seconds: player.setPosition(seconds * 1000))
    toggle.clicked.connect(toggle_play)
    player.setSource(QUrl.fromLocalFile(path))
    try:
        dialog.exec()
    finally:
        player.stop()
        dialog.deleteLater()
