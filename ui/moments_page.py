"""Moments timeline: local photo stories with user-authored mood records."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QDateTime, QSize, QThread, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDateTimeEdit, QDialog,
    QDialogButtonBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QPushButton, QSlider, QSplitter, QTextEdit, QVBoxLayout, QWidget,
)

from core.moments import (
    IMAGE_EXTENSIONS, MomentStore, discover_photos, suggest_groups,
    summarize_context,
)
from core.thumbnail_cache import thumbnail_cache


MOODS = [
    "", "开心", "兴奋", "满足", "平静", "温暖", "怀念", "期待",
    "疲惫", "低落", "紧张", "复杂",
]


def _button(text, accent=False, danger=False):
    button = QPushButton(text)
    if danger:
        colors = "background:#fff0f1;color:#c84655;border:1px solid #ffd1d6;"
    elif accent:
        colors = "background:#658ee8;color:white;border:none;"
    else:
        colors = ("background:rgba(255,255,255,0.72);color:#42536a;"
                  "border:1px solid rgba(255,255,255,0.94);")
    button.setStyleSheet(
        f"QPushButton{{{colors}padding:8px 15px;border-radius:7px;font-weight:600;}}"
        "QPushButton:hover{background:#eef4ff;color:#365fa9;}"
        "QPushButton:disabled{background:#e8ebf0;color:#9aa4b2;}"
    )
    button.setCursor(Qt.PointingHandCursor)
    return button


def _iso_to_qdatetime(value):
    parsed = QDateTime.fromString(str(value or ""), Qt.ISODate)
    return parsed if parsed.isValid() else QDateTime.currentDateTime()


class MomentEditorDialog(QDialog):
    """Create/edit dialog. It only returns metadata; persistence stays in the page."""

    def __init__(self, moment=None, parent=None):
        super().__init__(parent)
        self._moment = moment or {}
        self._paths = [asset["asset_path"] for asset in self._moment.get("assets", [])]
        self.setWindowTitle("编辑时刻" if moment else "新建时刻")
        self.resize(720, 700)
        self.setStyleSheet(
            "QDialog{background:#f3f6fb;}"
            "QLineEdit,QTextEdit,QComboBox,QDateTimeEdit,QListWidget{"
            "background:white;border:1px solid #dce4ef;border-radius:7px;padding:7px;}"
            "QLabel{color:#4c5c70;}"
        )
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(12)

        form = QFormLayout()
        form.setSpacing(10)
        self.title_edit = QLineEdit(self._moment.get("title", ""))
        self.title_edit.setPlaceholderText("例如：上海兽展第二天")
        form.addRow("标题 *", self.title_edit)

        self.mood_combo = QComboBox()
        self.mood_combo.setEditable(True)
        self.mood_combo.addItems(MOODS)
        mood = self._moment.get("mood", "")
        self.mood_combo.setCurrentText(mood)
        self.mood_combo.lineEdit().setPlaceholderText("真实心情由你填写")
        form.addRow("心情", self.mood_combo)

        intensity_row = QWidget()
        intensity_layout = QHBoxLayout(intensity_row)
        intensity_layout.setContentsMargins(0, 0, 0, 0)
        self.intensity = QSlider(Qt.Horizontal)
        self.intensity.setRange(0, 10)
        self.intensity.setValue(int(self._moment.get("mood_intensity", 0) or 0))
        self.intensity_value = QLabel()
        self.intensity.valueChanged.connect(self._sync_intensity)
        intensity_layout.addWidget(self.intensity, 1)
        intensity_layout.addWidget(self.intensity_value)
        self._sync_intensity(self.intensity.value())
        form.addRow("心情强度", intensity_row)

        self.start_edit = QDateTimeEdit(_iso_to_qdatetime(self._moment.get("event_start")))
        self.start_edit.setCalendarPopup(True)
        self.start_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.end_edit = QDateTimeEdit(_iso_to_qdatetime(self._moment.get("event_end")))
        self.end_edit.setCalendarPopup(True)
        self.end_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        form.addRow("开始时间", self.start_edit)
        form.addRow("结束时间", self.end_edit)

        self.location_edit = QLineEdit(self._moment.get("location", ""))
        self.location_edit.setPlaceholderText("可选，例如：上海")
        form.addRow("地点", self.location_edit)
        self.atmosphere_edit = QLineEdit(self._moment.get("atmosphere", ""))
        self.atmosphere_edit.setPlaceholderText("画面氛围，可填写：热闹、温馨、安静……")
        form.addRow("现场氛围", self.atmosphere_edit)
        root.addLayout(form)

        root.addWidget(QLabel("经历记录"))
        self.note_edit = QTextEdit(self._moment.get("note", ""))
        self.note_edit.setPlaceholderText("写下当时发生了什么，以及真正的感受……")
        self.note_edit.setMinimumHeight(105)
        root.addWidget(self.note_edit)

        asset_head = QHBoxLayout()
        asset_head.addWidget(QLabel("现场照片"))
        asset_head.addStretch(1)
        add_button = _button("添加照片")
        remove_button = _button("移除所选")
        add_button.clicked.connect(self._add_photos)
        remove_button.clicked.connect(self._remove_selected)
        asset_head.addWidget(add_button)
        asset_head.addWidget(remove_button)
        root.addLayout(asset_head)
        self.asset_list = QListWidget()
        self.asset_list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.asset_list.setMinimumHeight(150)
        root.addWidget(self.asset_list, 1)
        self._render_assets()

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _sync_intensity(self, value):
        self.intensity_value.setText("未记录" if value == 0 else f"{value}/10")
        self.intensity_value.setMinimumWidth(48)

    def _render_assets(self):
        self.asset_list.clear()
        for path in self._paths:
            item = QListWidgetItem(os.path.basename(path))
            item.setToolTip(path)
            item.setData(Qt.UserRole, path)
            if not os.path.isfile(path):
                item.setText(f"{os.path.basename(path)}  （文件不存在）")
            self.asset_list.addItem(item)

    def _add_photos(self):
        patterns = " ".join(f"*{ext}" for ext in sorted(IMAGE_EXTENSIONS))
        paths, _ = QFileDialog.getOpenFileNames(
            self, "选择现场照片", "", f"图片 ({patterns});;所有文件 (*)")
        known = set(self._paths)
        for path in paths:
            normalized = os.path.abspath(path).replace("\\", "/")
            if normalized not in known:
                self._paths.append(normalized)
                known.add(normalized)
        self._render_assets()

    def _remove_selected(self):
        removed = {item.data(Qt.UserRole) for item in self.asset_list.selectedItems()}
        self._paths = [path for path in self._paths if path not in removed]
        self._render_assets()

    def _accept(self):
        if not self.title_edit.text().strip():
            QMessageBox.information(self, "缺少标题", "请为这段经历填写一个标题。")
            self.title_edit.setFocus()
            return
        if self.end_edit.dateTime() < self.start_edit.dateTime():
            QMessageBox.information(self, "时间不正确", "结束时间不能早于开始时间。")
            return
        self.accept()

    def values(self):
        return {
            "title": self.title_edit.text().strip(),
            "mood": self.mood_combo.currentText().strip(),
            "mood_intensity": self.intensity.value(),
            "event_start": self.start_edit.dateTime().toString(Qt.ISODate),
            "event_end": self.end_edit.dateTime().toString(Qt.ISODate),
            "location": self.location_edit.text().strip(),
            "atmosphere": self.atmosphere_edit.text().strip(),
            "note": self.note_edit.toPlainText().strip(),
            "assets": list(self._paths),
        }


class _SuggestionWorker(QThread):
    done = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, photo_root, excluded, gap_minutes=120, parent=None):
        super().__init__(parent)
        self.photo_root = str(photo_root)
        self.excluded = set(excluded)
        self.gap_minutes = int(gap_minutes)

    def run(self):
        try:
            paths = discover_photos(
                self.photo_root, cancelled=self.isInterruptionRequested)
            if self.isInterruptionRequested():
                self.cancelled.emit()
                return
            result = suggest_groups(
                paths, excluded=self.excluded,
                max_gap_minutes=self.gap_minutes, min_assets=2,
                cancelled=self.isInterruptionRequested)
            if self.isInterruptionRequested():
                self.cancelled.emit()
                return
            self.done.emit(result)
        except Exception as exc:
            self.failed.emit(str(exc))


class _MomentContextWorker(QThread):
    done = Signal(object, object)
    failed = Signal(object, str)

    def __init__(self, token, paths, parent=None):
        super().__init__(parent)
        self.token = token
        self.paths = list(paths)

    def run(self):
        try:
            context = summarize_context(
                self.paths, cancelled=self.isInterruptionRequested)
            if not self.isInterruptionRequested():
                self.done.emit(self.token, context)
        except Exception as exc:
            if not self.isInterruptionRequested():
                self.failed.emit(self.token, str(exc))


class SuggestionDialog(QDialog):
    def __init__(self, suggestions, parent=None):
        super().__init__(parent)
        self.suggestions = suggestions
        self.setWindowTitle("自动整理建议")
        self.resize(680, 460)
        root = QVBoxLayout(self)
        title = QLabel("选择要创建的时刻")
        title.setStyleSheet("font-size:18px;font-weight:700;color:#27384f;")
        root.addWidget(title)
        hint = QLabel("系统仅按拍摄时间提出建议；创建后可补充真实心情、地点和文字。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#718096;")
        root.addWidget(hint)
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.NoSelection)
        for index, suggestion in enumerate(suggestions):
            start = suggestion["event_start"].replace("T", " ")[:16]
            end = suggestion["event_end"].replace("T", " ")[:16]
            item = QListWidgetItem(
                f"{suggestion['title']}  ·  {len(suggestion['assets'])} 张\n{start} - {end}")
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked)
            item.setData(Qt.UserRole, index)
            item.setSizeHint(QSize(0, 52))
            self.list.addItem(item)
        root.addWidget(self.list, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("创建所选时刻")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def selected(self):
        result = []
        for row in range(self.list.count()):
            item = self.list.item(row)
            if item.checkState() == Qt.Checked:
                result.append(self.suggestions[item.data(Qt.UserRole)])
        return result


class MomentsPage(QWidget):
    """Timeline and detail UI backed by :class:`MomentStore`."""

    open_photo_requested = Signal(str)

    def __init__(self, store=None, photo_root=None, parent=None):
        super().__init__(parent)
        self._store = store
        self.photo_root = Path(photo_root or Path(__file__).resolve().parents[1] / "photos")
        self._suggest_worker = None
        self._context_worker = None
        self._context_pending = None
        self._context_token = None
        self._closing = False
        self._current_id = None
        self._build_ui()

    @property
    def store(self):
        # Preserve the existing fast first frame: create the small database only
        # when the page is opened or a moment search is actually requested.
        if self._store is None:
            self._store = MomentStore()
        return self._store

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(12)
        head = QHBoxLayout()
        title_box = QVBoxLayout()
        title = QLabel("时刻与回忆")
        title.setStyleSheet("font-size:24px;font-weight:800;color:#25364d;")
        subtitle = QLabel("把同一次经历的照片、人物和真实心情保存在一起")
        subtitle.setStyleSheet("font-size:12px;color:#7b899b;")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        head.addLayout(title_box)
        head.addStretch(1)
        self.auto_button = _button("自动整理", accent=False)
        self.auto_button.setToolTip("按拍摄时间在后台建议时刻，不会移动照片")
        self.new_button = _button("新建时刻", accent=True)
        self.auto_button.clicked.connect(self._start_suggestions)
        self.new_button.clicked.connect(self._create)
        head.addWidget(self.auto_button)
        head.addWidget(self.new_button)
        root.addLayout(head)

        filters = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索标题、心情、地点、文字或照片名")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setStyleSheet(
            "QLineEdit{background:rgba(255,255,255,0.76);border:1px solid white;"
            "border-radius:8px;padding:9px 12px;color:#34465e;}"
        )
        self.mood_filter = QComboBox()
        self.mood_filter.addItem("全部心情", "")
        self.search_edit.textChanged.connect(self.refresh)
        self.mood_filter.currentIndexChanged.connect(self.refresh)
        filters.addWidget(self.search_edit, 1)
        filters.addWidget(self.mood_filter)
        root.addLayout(filters)

        splitter = QSplitter(Qt.Horizontal)
        self.timeline = QListWidget()
        self.timeline.setMinimumWidth(330)
        self.timeline.setMaximumWidth(430)
        self.timeline.setStyleSheet(
            "QListWidget{background:rgba(255,255,255,0.58);border:1px solid white;"
            "border-radius:8px;padding:6px;}"
            "QListWidget::item{padding:12px;margin:3px;border-radius:7px;color:#42536a;}"
            "QListWidget::item:selected{background:#dce9ff;color:#284e8e;}"
        )
        self.timeline.currentItemChanged.connect(self._selection_changed)
        splitter.addWidget(self.timeline)

        detail = QFrame()
        detail.setStyleSheet(
            "QFrame{background:rgba(255,255,255,0.62);border:1px solid white;border-radius:8px;}"
            "QLabel{background:transparent;border:none;}"
        )
        detail_layout = QVBoxLayout(detail)
        detail_layout.setContentsMargins(22, 20, 22, 20)
        self.detail_title = QLabel("选择一个时刻")
        self.detail_title.setWordWrap(True)
        self.detail_title.setStyleSheet("font-size:22px;font-weight:750;color:#27384f;")
        self.detail_meta = QLabel("从左侧时间线查看经历，或创建新的时刻。")
        self.detail_meta.setWordWrap(True)
        self.detail_meta.setStyleSheet("color:#6d7c90;font-size:13px;")
        self.detail_context = QLabel("")
        self.detail_context.setWordWrap(True)
        self.detail_context.setStyleSheet("color:#526b88;font-size:12px;padding:5px 0;")
        self.detail_note = QLabel("")
        self.detail_note.setWordWrap(True)
        self.detail_note.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.detail_note.setStyleSheet("color:#3f4e62;font-size:14px;padding:10px 0;")
        detail_layout.addWidget(self.detail_title)
        detail_layout.addWidget(self.detail_meta)
        detail_layout.addWidget(self.detail_context)
        detail_layout.addWidget(self.detail_note)
        photo_head = QHBoxLayout()
        self.photo_count = QLabel("")
        self.photo_count.setStyleSheet("font-weight:650;color:#51637b;")
        photo_head.addWidget(self.photo_count)
        photo_head.addStretch(1)
        detail_layout.addLayout(photo_head)
        self.photo_list = QListWidget()
        self.photo_list.setViewMode(QListWidget.IconMode)
        self.photo_list.setIconSize(QSize(128, 100))
        self.photo_list.setGridSize(QSize(150, 135))
        self.photo_list.setResizeMode(QListWidget.Adjust)
        self.photo_list.setMovement(QListWidget.Static)
        self.photo_list.setStyleSheet("QListWidget{background:transparent;border:none;}")
        self.photo_list.itemDoubleClicked.connect(
            lambda item: self.open_photo_requested.emit(item.data(Qt.UserRole)))
        detail_layout.addWidget(self.photo_list, 1)
        actions = QHBoxLayout()
        actions.addStretch(1)
        self.edit_button = _button("编辑")
        self.delete_button = _button("删除记录", danger=True)
        self.edit_button.clicked.connect(self._edit)
        self.delete_button.clicked.connect(self._delete)
        self.edit_button.setEnabled(False)
        self.delete_button.setEnabled(False)
        actions.addWidget(self.edit_button)
        actions.addWidget(self.delete_button)
        detail_layout.addLayout(actions)
        splitter.addWidget(detail)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        root.addWidget(splitter, 1)

        self.status = QLabel("")
        self.status.setStyleSheet("font-size:12px;color:#6b7b90;")
        root.addWidget(self.status)

    def refresh(self, *_args, select_id=None):
        selected = select_id or self._current_id
        try:
            moods = self.store.moods()
            rows = self.store.list(
                query=self.search_edit.text(), mood=self.mood_filter.currentData())
        except Exception as exc:
            self.timeline.clear()
            self._show_moment(None)
            self.detail_title.setText("回忆记录暂时无法读取")
            self.detail_meta.setText("请检查程序目录是否可写，然后点击“回忆”重新加载。")
            self.status.setText(f"读取失败：{exc}")
            return
        current_mood = self.mood_filter.currentData()
        self.mood_filter.blockSignals(True)
        self.mood_filter.clear()
        self.mood_filter.addItem("全部心情", "")
        for mood in moods:
            self.mood_filter.addItem(mood, mood)
        index = self.mood_filter.findData(current_mood)
        self.mood_filter.setCurrentIndex(max(0, index))
        self.mood_filter.blockSignals(False)

        self.timeline.blockSignals(True)
        self.timeline.clear()
        target_row = -1
        for row, moment in enumerate(rows):
            date = (moment.get("event_start") or moment.get("created_at") or "")[:10]
            mood = moment.get("mood") or "心情未记录"
            place = f" · {moment['location']}" if moment.get("location") else ""
            text = (f"{moment['title']}\n{date} · {mood}{place} · "
                    f"{moment.get('asset_count', 0)} 张")
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, moment["id"])
            item.setSizeHint(QSize(0, 66))
            self.timeline.addItem(item)
            if moment["id"] == selected:
                target_row = row
        self.timeline.blockSignals(False)
        self.status.setText(f"共 {len(rows)} 个时刻 · 所有记录仅保存在本机")
        if target_row >= 0:
            self.timeline.setCurrentRow(target_row)
        elif rows:
            self.timeline.setCurrentRow(0)
        else:
            self._show_moment(None)

    def select_moment(self, moment_id):
        self.refresh(select_id=moment_id)

    def _selection_changed(self, current, _previous):
        moment_id = current.data(Qt.UserRole) if current else None
        try:
            moment = self.store.get(moment_id) if moment_id else None
        except Exception as exc:
            self.status.setText(f"读取时刻失败：{exc}")
            moment = None
        self._show_moment(moment)

    def _show_moment(self, moment):
        self.photo_list.clear()
        self._current_id = moment.get("id") if moment else None
        self.edit_button.setEnabled(bool(moment))
        self.delete_button.setEnabled(bool(moment))
        if not moment:
            self._queue_context([])
            self.detail_title.setText("还没有时刻")
            self.detail_meta.setText("新建一段经历，或让系统按拍摄时间自动提出整理建议。")
            self.detail_context.setText("")
            self.detail_note.setText("")
            self.photo_count.setText("")
            return
        self.detail_title.setText(moment["title"])
        start = (moment.get("event_start") or "").replace("T", " ")[:16]
        end = (moment.get("event_end") or "").replace("T", " ")[:16]
        when = start if start == end or not end else f"{start} - {end}"
        meta = [part for part in (
            when,
            moment.get("location"),
            f"心情：{moment.get('mood')}" if moment.get("mood") else "心情未记录",
            (f"强度 {moment.get('mood_intensity')}/10"
             if moment.get("mood_intensity") else ""),
            f"氛围：{moment.get('atmosphere')}" if moment.get("atmosphere") else "",
        ) if part]
        self.detail_meta.setText("  ·  ".join(meta))
        self.detail_note.setText(moment.get("note") or "尚未写下这段经历。")
        assets = moment.get("assets", [])
        self.photo_count.setText(f"现场照片 · {len(assets)}")
        for asset in assets:
            self._add_photo_item(asset["asset_path"])
        self._queue_context([asset["asset_path"] for asset in assets])

    def _queue_context(self, paths):
        token = object()
        self._context_token = token
        self.detail_context.setText("正在读取已有角色与分类…" if paths else "")
        worker = self._context_worker
        if worker is not None and worker.isRunning():
            worker.requestInterruption()
            self._context_pending = (token, list(paths)) if paths else None
            return
        self._context_pending = None
        if paths and not self._closing:
            self._start_context_worker(token, paths)

    def _start_context_worker(self, token, paths):
        worker = _MomentContextWorker(token, paths, parent=self)
        worker.done.connect(self._context_done)
        worker.failed.connect(self._context_failed)
        worker.finished.connect(lambda w=worker: self._context_finished(w))
        self._context_worker = worker
        worker.start()

    def _context_done(self, token, context):
        if token is not self._context_token:
            return
        parts = []
        roles = list(context.get("roles") or [])
        if roles:
            shown = "、".join(roles[:8])
            if len(roles) > 8:
                shown += f" 等 {len(roles)} 个角色"
            parts.append("参与者：" + shown)
        categories = list(context.get("categories") or [])
        if categories:
            parts.append("照片内容：" + "、".join(
                f"{name} {count} 张" for name, count in categories))
        if not parts:
            parts.append("这些照片尚无可显示的角色或 AI 分类信息")
        errors = list(context.get("errors") or [])
        if errors:
            parts.append("部分信息未读取：" + "；".join(errors))
        self.detail_context.setText("\n".join(parts))

    def _context_failed(self, token, error):
        if token is self._context_token:
            self.detail_context.setText(f"角色与分类信息暂不可用：{error}")

    def _context_finished(self, worker):
        if self._context_worker is worker:
            self._context_worker = None
        worker.deleteLater()
        pending = self._context_pending
        self._context_pending = None
        if pending and not self._closing:
            self._start_context_worker(*pending)

    def _add_photo_item(self, path):
        item = QListWidgetItem(os.path.basename(path))
        item.setData(Qt.UserRole, path)
        item.setToolTip("双击在照片页打开\n" + path)
        if not os.path.isfile(path):
            item.setText(f"{os.path.basename(path)}\n文件不存在")
        else:
            try:
                cached = thumbnail_cache.get_cached(path, 128)
            except Exception:
                cached = None
            if cached:
                pixmap = QPixmap(cached)
                if not pixmap.isNull():
                    item.setIcon(QIcon(pixmap))
            else:
                try:
                    thumbnail_cache.request(
                        path, 128, None,
                        on_ready=lambda cache_path, it=item: self._apply_icon(it, cache_path))
                except Exception:
                    pass
        self.photo_list.addItem(item)

    def _apply_icon(self, item, cache_path):
        try:
            if not cache_path or item.listWidget() is not self.photo_list:
                return
            pixmap = QPixmap(cache_path)
            if not pixmap.isNull():
                item.setIcon(QIcon(pixmap))
        except RuntimeError:
            pass  # 页面或条目已销毁，丢弃迟到的缩略图回调。

    def _create(self):
        dialog = MomentEditorDialog(parent=self)
        if dialog.exec() != QDialog.Accepted:
            return
        values = dialog.values()
        assets = values.pop("assets")
        try:
            moment_id = self.store.create(assets=assets, **values)
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", str(exc))
            return
        self.refresh(select_id=moment_id)

    def _edit(self):
        try:
            moment = self.store.get(self._current_id) if self._current_id else None
        except Exception as exc:
            QMessageBox.critical(self, "读取失败", str(exc))
            return
        if not moment:
            return
        dialog = MomentEditorDialog(moment, self)
        if dialog.exec() != QDialog.Accepted:
            return
        values = dialog.values()
        assets = values.pop("assets")
        try:
            self.store.update(moment["id"], assets=assets, **values)
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", str(exc))
            return
        self.refresh(select_id=moment["id"])

    def _delete(self):
        try:
            moment = self.store.get(self._current_id) if self._current_id else None
        except Exception as exc:
            QMessageBox.critical(self, "读取失败", str(exc))
            return
        if not moment:
            return
        answer = QMessageBox.question(
            self, "删除时刻记录",
            f"只删除「{moment['title']}」的记录，不会删除任何照片。\n\n确定继续吗？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        self.store.delete(moment["id"])
        self._current_id = None
        self.refresh()

    def _start_suggestions(self):
        if self._suggest_worker is not None and self._suggest_worker.isRunning():
            self._suggest_worker.requestInterruption()
            self.status.setText("正在取消自动整理……")
            return
        try:
            assigned = self.store.assigned_paths()
        except Exception as exc:
            QMessageBox.critical(self, "自动整理失败", str(exc))
            return
        worker = _SuggestionWorker(self.photo_root, assigned, parent=self)
        worker.done.connect(self._suggestions_done)
        worker.failed.connect(self._suggestions_failed)
        worker.cancelled.connect(self._suggestions_cancelled)
        worker.finished.connect(lambda: self._finish_worker(worker))
        self._suggest_worker = worker
        self.auto_button.setText("取消整理")
        self.status.setText("正在后台读取拍摄时间并整理现场照片……")
        worker.start()

    def _finish_worker(self, worker):
        if self._suggest_worker is worker:
            self._suggest_worker = None
        self.auto_button.setText("自动整理")
        worker.deleteLater()

    def _suggestions_done(self, suggestions):
        if not suggestions:
            self.status.setText("没有发现新的成组照片；单张照片不会被强制创建为时刻。")
            QMessageBox.information(self, "自动整理", "没有发现可建议的新时刻。")
            return
        dialog = SuggestionDialog(suggestions, self)
        if dialog.exec() != QDialog.Accepted:
            self.status.setText("已取消创建，照片和现有记录均未改变。")
            return
        selected = dialog.selected()
        created = []
        try:
            for suggestion in selected:
                created.append(self.store.create(
                    title=suggestion["title"], assets=suggestion["assets"],
                    event_start=suggestion["event_start"],
                    event_end=suggestion["event_end"]))
        except Exception as exc:
            QMessageBox.critical(self, "创建失败", str(exc))
            self.refresh(select_id=created[-1] if created else None)
            return
        self.status.setText(f"已创建 {len(created)} 个时刻，可以继续补充心情和文字。")
        self.refresh(select_id=created[-1] if created else None)

    def _suggestions_failed(self, error):
        self.status.setText("自动整理失败，现有记录和照片没有改变。")
        QMessageBox.critical(self, "自动整理失败", str(error))

    def _suggestions_cancelled(self):
        self.status.setText("自动整理已取消，照片和记录均未改变。")

    def shutdown_worker(self, timeout_ms=3000):
        self._closing = True
        self._context_pending = None
        all_stopped = True
        for attr in ("_suggest_worker", "_context_worker"):
            worker = getattr(self, attr, None)
            if worker is None:
                continue
            if worker.isRunning():
                worker.requestInterruption()
                if not worker.wait(max(0, int(timeout_ms))):
                    all_stopped = False
                    continue
            setattr(self, attr, None)
        if all_stopped:
            # If another main-window task delays closing, this page remains usable.
            self._closing = False
        return all_stopped

