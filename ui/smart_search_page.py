"""Smart Search: image retrieval and non-destructive group review."""

from pathlib import Path

from PySide6.QtCore import QDate, QSize, Qt, QThread, Signal, Slot
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDateEdit, QFileDialog, QHBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QProgressBar, QPushButton, QSpinBox,
    QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

from core.thumbnail_cache import thumbnail_cache
from core.visual_search.index import VisualSearchCancelled
from core.visual_search.search import default_photos_dir
from core.visual_search.similarity_service import PhotoFilters, SimilarityService
from core.visual_search.video_search import search_video_moments
from ui.video_search_tab import VideoSearchTab


KINDS = {"exact": "相同文件", "burst": "疑似连拍", "near": "近似副本", "similar": "视觉相似"}
STATES = {"pending": "待审阅", "confirmed": "已确认", "ignored": "已忽略"}
PAGE_SIZE = 100


class _SmartSearchWorker(QThread):
    progress = Signal(str, int, int)

    def __init__(self, operation, parent):
        super().__init__(parent)
        self.operation = operation
        self.result = None
        self.error = None

    def run(self):
        try:
            self.result = self.operation(self.isInterruptionRequested, self.progress.emit)
        except VisualSearchCancelled:
            pass
        except Exception as exc:
            self.error = str(exc)


def _percent(value):
    field = QSpinBox()
    field.setRange(-100, 100)
    field.setValue(value)
    field.setSuffix("%")
    return field


def _thumb(item, path):
    def set_icon(cache_path):
        if cache_path:
            try:
                if item.listWidget() is not None:
                    item.setIcon(QIcon(cache_path))
            except RuntimeError:
                pass
    thumbnail_cache.request(path, 128, on_ready=set_icon)


class SmartSearchPage(QWidget):
    open_photo_requested = Signal(str)
    extract_video_requested = Signal()

    def __init__(self, service=None, parent=None):
        super().__init__(parent)
        self.service = service if service is not None else SimilarityService()
        self._reference = None
        self._worker = None
        self._handler = None
        self._cancelled = False
        self._results = []
        self._groups = []
        self._recommendations = {}
        self._build()

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 14)
        title = QLabel("智能搜索")
        title.setStyleSheet("font-size:24px;font-weight:700;color:#25364d;")
        root.addWidget(title)
        self.tabs = QTabWidget()
        self.tabs.setStyleSheet(
            "QTabWidget::pane,QListWidget{background:rgba(255,255,255,155);"
            "border:1px solid rgba(255,255,255,225);border-radius:8px;}"
            "QTabBar::tab{padding:8px 18px;color:#354761;}"
            "QTabBar::tab:selected,QListWidget::item:selected{background:#dceaff;color:#284e8e;}"
            "QPushButton{background:#f1f6ff;color:#314866;border:1px solid #d5e2f2;"
            "padding:6px 12px;border-radius:7px;}"
            "QPushButton:hover{background:#e0edff;}"
            "QPushButton:disabled{color:#8998ab;}")
        self.tabs.addTab(self._build_search(), "以图找图")
        self.tabs.addTab(self._build_groups(), "连拍与相似组")
        self.video = VideoSearchTab(_thumb)
        self.video.search_requested.connect(self._search_video)
        self.video.extract_requested.connect(self.extract_video_requested)
        self.video.frame_requested.connect(self.open_photo_requested)
        self.video.playback_failed.connect(self._show_video_error)
        self.tabs.addTab(self.video, "视频内容")
        root.addWidget(self.tabs, 1)
        footer = QHBoxLayout()
        self.status = QLabel("选择参考照片开始搜索，或打开连拍与相似组。")
        self.status.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.setFixedWidth(140)
        self.progress.hide()
        self.cancel = QPushButton("取消任务")
        self.cancel.clicked.connect(self._cancel)
        self.cancel.hide()
        footer.addWidget(self.status, 1)
        footer.addWidget(self.progress)
        footer.addWidget(self.cancel)
        root.addLayout(footer)

    def _build_search(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        top = QHBoxLayout()
        self.pick = QPushButton("选择参考照片")
        self.pick.clicked.connect(self._choose_reference)
        self.reference_label = QLabel("未选择照片")
        self.reference_label.setTextFormat(Qt.PlainText)
        self.search_button = QPushButton("搜索 / 应用筛选")
        self.search_button.clicked.connect(self._search)
        top.addWidget(self.pick)
        top.addWidget(self.reference_label, 1)
        top.addWidget(self.search_button)
        layout.addLayout(top)

        filters = QHBoxLayout()
        self.minimum, self.maximum = _percent(50), _percent(100)
        self.roles = QComboBox()
        self.roles.addItem("全部角色", "")
        self.roles.setMaximumWidth(240)
        self.favorites = QComboBox()
        for text, value in (("全部照片", None), ("仅收藏", True), ("仅未收藏", False)):
            self.favorites.addItem(text, value)
        filters.addWidget(QLabel("相似度"))
        filters.addWidget(self.minimum)
        filters.addWidget(QLabel("至"))
        filters.addWidget(self.maximum)
        filters.addWidget(self.roles)
        filters.addWidget(self.favorites)
        filters.addStretch()
        layout.addLayout(filters)

        dates = QHBoxLayout()
        self.use_dates = QCheckBox("按拍摄日期")
        self.from_date, self.to_date = QDateEdit(QDate.currentDate().addMonths(-1)), QDateEdit(QDate.currentDate())
        dates.addWidget(self.use_dates)
        for widget in (self.from_date, self.to_date):
            widget.setCalendarPopup(True)
            widget.setDisplayFormat("yyyy-MM-dd")
            widget.setEnabled(False)
            self.use_dates.toggled.connect(widget.setEnabled)
            dates.addWidget(widget)
        dates.addStretch()
        layout.addLayout(dates)

        self.results = self._photo_list()
        layout.addWidget(self.results, 1)
        self.more_results = QPushButton("显示更多照片")
        self.more_results.clicked.connect(self._append_results)
        self.more_results.hide()
        layout.addWidget(self.more_results)
        return page

    def _build_groups(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        top = QHBoxLayout()
        self.group_minimum = _percent(86)
        self.group_minimum.setMinimum(0)
        self.scan_groups = QPushButton("发现相似组")
        self.scan_groups.clicked.connect(self._find_groups)
        self.group_filter = QComboBox()
        for label, value in (("待审阅", "pending"), ("全部分组", ""), ("已确认", "confirmed"), ("已忽略", "ignored")):
            self.group_filter.addItem(label, value)
        self.group_filter.currentIndexChanged.connect(self._render_groups)
        top.addWidget(QLabel("组内最低相似度"))
        top.addWidget(self.group_minimum)
        top.addWidget(self.scan_groups)
        top.addStretch()
        top.addWidget(self.group_filter)
        layout.addLayout(top)

        splitter = QSplitter()
        self.group_list = QListWidget()
        self.group_list.setMinimumWidth(235)
        self.group_list.currentItemChanged.connect(self._show_group)
        splitter.addWidget(self.group_list)
        self.members = self._photo_list()
        splitter.addWidget(self.members)
        splitter.setStretchFactor(1, 1)
        layout.addWidget(splitter, 1)
        self.more_groups = QPushButton("显示更多分组")
        self.more_groups.clicked.connect(self._append_groups)
        self.more_groups.hide()
        layout.addWidget(self.more_groups)
        row = QHBoxLayout()
        row.addWidget(QLabel("取消勾选可排除组内照片，双击查看原图。"), 1)
        self.recommend_button = QPushButton("推荐保留")
        self.recommend_button.setEnabled(False)
        self.recommend_button.clicked.connect(self._recommend_group)
        row.addWidget(self.recommend_button)
        self.confirm = QPushButton("确认所选照片")
        self.ignore = QPushButton("忽略整组")
        self.reset = QPushButton("恢复待审阅")
        for button, state in ((self.confirm, "confirmed"), (self.ignore, "ignored"), (self.reset, "pending")):
            button.setEnabled(False)
            button.clicked.connect(lambda _checked=False, s=state: self._save_group(s))
            row.addWidget(button)
        layout.addLayout(row)
        return page

    def _photo_list(self):
        view = QListWidget()
        view.setIconSize(QSize(100, 76))
        view.setUniformItemSizes(True)
        view.itemDoubleClicked.connect(
            lambda item: self.open_photo_requested.emit(item.data(Qt.UserRole)))
        return view

    def showEvent(self, event):
        super().showEvent(event)
        if self._worker is None:
            self._start(lambda cancel, _: self.service.metadata.read(cancelled=cancel)[0],
                        self._load_roles, quiet=True)

    def closeEvent(self, event):
        if not self.shutdown_workers(0):
            event.ignore()
            return
        super().closeEvent(event)

    def _load_roles(self, roles):
        if not roles and self.roles.count() == 1:
            return
        current = self.roles.currentData()
        self.roles.clear()
        self.roles.addItem("全部角色", "")
        for role_id, name in roles:
            self.roles.addItem(name, role_id)
        self.roles.setCurrentIndex(max(0, self.roles.findData(current)))

    def _choose_reference(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择参考照片", self._reference or default_photos_dir(),
            "照片 (*.jpg *.jpeg *.png *.webp *.bmp *.tif *.tiff)")
        if path:
            self.select_reference(path)

    def select_reference(self, path):
        if self._worker is not None:
            return
        self._reference = path
        self.reference_label.setText(Path(path).name)
        self.reference_label.setToolTip(path)
        self.tabs.setCurrentIndex(0)
        self._search()

    def _search(self):
        if not self._reference:
            self.status.setText("请先选择参考照片。")
            return
        try:
            start = self.from_date.date().toPython() if self.use_dates.isChecked() else None
            end = self.to_date.date().toPython() if self.use_dates.isChecked() else None
            filters = PhotoFilters(self.minimum.value() / 100, self.maximum.value() / 100,
                                   self.roles.currentData(), start, end, self.favorites.currentData())
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        reference = self._reference
        if self._start(lambda cancel, progress: self.service.search(
                reference, filters, cancel, progress, limit=None), self._show_results,
                uses_index=True):
            self._results = []
            self.results.clear()
            self.more_results.hide()

    def _find_groups(self):
        minimum = self.group_minimum.value() / 100
        self._start(lambda cancel, progress: self.service.groups(minimum, cancel, progress),
                    self._show_groups, uses_index=True)

    def _search_video(self, query):
        if not query:
            self.status.setText("请输入想找的视频画面。")
            return
        if self._start(lambda cancel, progress: search_video_moments(
                query, cancelled=cancel, progress=progress),
                self._show_video_hits, uses_index=True):
            self.video.render([])

    def _show_video_hits(self, result):
        hits = result["hits"]
        self.video.render(hits)
        if not result["frames"]:
            message = "暂无可搜索的视频画面。请选择视频抽帧，并保留原视频。"
        else:
            message = f"找到 {len(hits)} 个视频时刻 · 共 {result['frames']} 张候选帧"
        self._report(message, result)

    def _show_video_error(self, message):
        self.status.setText(message)

    def _show_results(self, result):
        self._load_roles(result["roles"])
        self._results = result["photos"]
        self.results.clear()
        self._append_results()
        self._report(f"找到 {result['count']} 张相似照片", result["stats"])

    def _append_results(self):
        start = self.results.count()
        for photo in self._results[start:start + PAGE_SIZE]:
            self._add_photo(self.results, photo, f"{photo['score']:.1%}")
        self.more_results.setVisible(self.results.count() < len(self._results))

    def _show_groups(self, result):
        self._groups = result["groups"]
        self._recommendations.clear()
        self._render_groups()
        self._report(f"发现 {len(self._groups)} 组 · 可按审阅状态切换", result["stats"])

    def _render_groups(self, *_args):
        self.group_list.clear()
        state = self.group_filter.currentData()
        self._visible_groups = [i for i, group in enumerate(self._groups)
                                if not state or group["state"] == state]
        self._append_groups()
        if self.group_list.count():
            self.group_list.setCurrentRow(0)

    def _append_groups(self):
        start = self.group_list.count()
        for i in self._visible_groups[start:start + PAGE_SIZE]:
            group = self._groups[i]
            item = QListWidgetItem(
                f"{KINDS[group['kind']]} · {len(group['photos'])} 张 · {group['score']:.0%}\n"
                + STATES[group["state"]])
            item.setData(Qt.UserRole, i)
            self.group_list.addItem(item)
        self.more_groups.setVisible(self.group_list.count() < len(self._visible_groups))

    def _show_group(self, item, _previous=None):
        self.members.clear()
        if item is not None:
            group = self._groups[item.data(Qt.UserRole)]
            selected = group["selected"] if group["state"] == "confirmed" else None
            recommendation = self._recommendations.get(group["key"])
            for photo in group["photos"]:
                self._add_photo(self.members, photo, self._member_details(photo, recommendation),
                                selected is None or photo["path"] in selected)
        self._update_buttons()

    @staticmethod
    def _member_details(photo, recommendation):
        date = photo.get("taken_at", "").replace("T", " ")
        if not recommendation:
            return date
        path = photo["path"]
        row = next((row for row in recommendation["photos"] if row["path"] == path), None)
        if row is None:
            return "无法评分 · " + date
        if recommendation["exact"]:
            return "画质相同 · " + date
        metrics = f"清晰度 {row['sharpness']:.0%} · 曝光 {row['exposure']:.0%} · 高光溢出 {row['clipping']:.1%}"
        prefix = "建议保留 · " if recommendation["best"] == path else ""
        return f"{prefix}{metrics}" + (f" · {date}" if date else "")

    def _recommend_group(self):
        item = self.group_list.currentItem()
        if item is None:
            return
        group = self._groups[item.data(Qt.UserRole)]
        key = group["key"]

        def show(result):
            self._recommendations[key] = result
            current = self.group_list.currentItem()
            if current is None or self._groups[current.data(Qt.UserRole)]["key"] != key:
                self.status.setText("上一组选片推荐已完成。")
                return
            by_path = {photo["path"]: photo for photo in group["photos"]}
            for i in range(self.members.count()):
                member = self.members.item(i)
                path = member.data(Qt.UserRole)
                member.setText(Path(path).name + "  ·  " + self._member_details(by_path[path], result))
            if result["exact"]:
                message = "组内为相同文件，按文件名或目录自行选择。"
            elif result["best"]:
                reason = "、".join(result["reasons"]) or "综合技术分较高"
                message = f"建议保留 {Path(result['best']).name} · {reason}"
            elif len(result["photos"]) < 2:
                message = "可评分照片少于两张。"
            else:
                message = "组内画质接近，可对照构图和表情后选择。"
            failed = len(result["unavailable"])
            self.status.setText(message + (f" · {failed} 张无法评分" if failed else ""))

        self._start(lambda cancel, progress: self.service.recommend(group, cancel, progress), show)

    @staticmethod
    def _add_photo(view, photo, subtitle, checked=None):
        path = photo["path"]
        item = QListWidgetItem(Path(path).name + (f"  ·  {subtitle}" if subtitle else ""))
        item.setToolTip(path)
        item.setData(Qt.UserRole, path)
        item.setSizeHint(QSize(0, 78))
        if checked is not None:
            item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
        view.addItem(item)
        _thumb(item, path)

    def _save_group(self, state):
        item = self.group_list.currentItem()
        if item is None:
            return
        group = self._groups[item.data(Qt.UserRole)]
        checked = [self.members.item(i).data(Qt.UserRole) for i in range(self.members.count())
                   if self.members.item(i).checkState() == Qt.Checked]
        if state == "confirmed" and len(checked) < 2:
            self.status.setText("确认分组至少需要勾选两张照片。")
            return
        selected = checked if state == "confirmed" else []

        def save(_cancel, _progress):
            self.service.reviews.save(group, state, selected)
            return True

        def saved(_result):
            group.update(state=state, selected=selected)
            self._render_groups()
            self.status.setText(f"分组{STATES[state]}。")

        self._start(save, saved, quiet=True, interruptible=False)

    def _report(self, message, stats):
        failed = stats.get("failed", 0)
        self.status.setText(message + (f" · {failed} 张照片未能索引" if failed else ""))

    def _update_buttons(self):
        idle = self._worker is None
        has_group = self.group_list.currentItem() is not None
        for button in (self.pick, self.search_button, self.scan_groups):
            button.setEnabled(idle)
        self.video.go.setEnabled(idle)
        for button in (self.confirm, self.ignore, self.reset, self.recommend_button):
            button.setEnabled(idle and has_group)

    def _start(self, operation, handler, quiet=False, interruptible=True, uses_index=False):
        if self._worker is not None:
            return False
        worker = _SmartSearchWorker(operation, self)
        self._worker = worker
        self._handler = handler
        self._cancelled = False
        self._interruptible = interruptible
        self._uses_index = uses_index
        worker.progress.connect(self._update_progress)
        worker.finished.connect(self._finished)
        self._update_buttons()
        self.cancel.setVisible(not quiet and interruptible)
        self.cancel.setEnabled(True)
        if not quiet:
            self._update_progress("正在准备", 0, 0)
        worker.start()
        return True

    @Slot(str, int, int)
    def _update_progress(self, stage, done, total):
        if self._worker is None or self._worker.isInterruptionRequested():
            return
        self.status.setText(stage)
        self.progress.setRange(0, total)
        self.progress.setValue(done)
        self.progress.show()

    def _cancel(self):
        if self._worker is not None and self._interruptible:
            self._cancelled = True
            self._worker.requestInterruption()
            self.cancel.setEnabled(False)
            self.status.setText("正在取消任务…")

    @Slot()
    def _finished(self):
        worker, handler = self._worker, self._handler
        if worker is None:
            return
        self._worker = None
        self._handler = None
        self.progress.hide()
        self.cancel.hide()
        self._update_buttons()
        try:
            if self._cancelled:
                self.status.setText("任务已取消。")
            elif worker.error:
                self.status.setText(f"操作失败 · {worker.error}")
            elif worker.result is None:
                self.status.setText("任务已取消。")
            else:
                handler(worker.result)
        finally:
            worker.deleteLater()

    def shutdown_workers(self, timeout_ms=0):
        worker = self._worker
        if worker is None or not worker.isRunning():
            return True
        self._cancel()
        return worker.wait(max(0, int(timeout_ms)))

    def uses_index(self):
        return self._worker is not None and self._uses_index
