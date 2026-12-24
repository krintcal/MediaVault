"""Custom polished PySide6 micro-widgets replacing raw Qt form controls."""

from __future__ import annotations

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListView,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from video_downloader.models import DownloadTask

from video_downloader.ui.icons import render_svg_pixmap
from video_downloader.ui.styles import ThemePalette


class ToggleSwitch(QWidget):
    """Custom macOS/iOS-style pill toggle switch with optional label."""

    toggled = Signal(bool)

    def __init__(self, label: str = "", checked: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._checked = checked
        self._active_color = QColor("#38bdf8")
        self._track_off_color = QColor("#334155")
        self._knob_color = QColor("#ffffff")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        self._pill = _SwitchPill(self)
        layout.addWidget(self._pill)

        self._label: QLabel | None = None
        if label:
            self._label = QLabel(label)
            self._label.setObjectName("sectionTitle")
            self._label.setWordWrap(True)
            layout.addWidget(self._label, stretch=1)

        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, state: bool) -> None:
        state = bool(state)
        if self._checked != state:
            self._checked = state
            self._pill.update()
            self.toggled.emit(self._checked)

    def apply_theme(self, theme: ThemePalette) -> None:
        self._active_color = QColor(theme.accent)
        self._track_off_color = QColor("#334155" if theme.is_dark else "#cbd5e1")
        self._pill.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self.setChecked(not self._checked)
        super().mouseReleaseEvent(event)


class _SwitchPill(QWidget):
    def __init__(self, owner: ToggleSwitch) -> None:
        super().__init__(owner)
        self._owner = owner
        self.setFixedSize(42, 24)

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)

        track_color = self._owner._active_color if self._owner.isChecked() else self._owner._track_off_color
        if not self._owner.isEnabled():
            track_color = QColor(track_color)
            track_color.setAlpha(110)

        painter.setBrush(track_color)
        painter.drawRoundedRect(0, 0, self.width(), self.height(), 12, 12)

        knob_x = self.width() - 21 if self._owner.isChecked() else 3
        painter.setBrush(self._owner._knob_color)
        painter.drawEllipse(knob_x, 3, 18, 18)
        painter.end()


class CleanComboBox(QComboBox):
    """QComboBox with a borderless translucent popup container (zero square corner artifacts)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        view = QListView(self)
        view.setUniformItemSizes(True)
        view.setSpacing(2)
        view.setFrameShape(QFrame.Shape.NoFrame)
        self.setView(view)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def showPopup(self) -> None:
        container = self.view().parentWidget()
        if container is not None:
            container.setWindowFlags(
                Qt.WindowType.Popup
                | Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.NoDropShadowWindowHint
            )
            container.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            if isinstance(container, QFrame):
                container.setFrameShape(QFrame.Shape.NoFrame)
                container.setLineWidth(0)
            container.setStyleSheet("border: none; background: transparent;")
        super().showPopup()


class _StepperIconButton(QPushButton):
    """Draws mathematically centered vector minus/plus strokes without font-metric drift."""

    def __init__(self, symbol: str, parent: QWidget | None = None) -> None:
        super().__init__("", parent)
        self._symbol = symbol
        self.setObjectName("stepperBtn")
        self.setFixedSize(28, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        color = self.palette().buttonText().color()
        if not self.isEnabled():
            color.setAlpha(90)
        pen = QPen(color, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        half = 4.5
        painter.drawLine(QPointF(cx - half, cy), QPointF(cx + half, cy))
        if self._symbol == "+":
            painter.drawLine(QPointF(cx, cy - half), QPointF(cx, cy + half))
        painter.end()


class PillStepper(QFrame):
    """Sleek rounded '−  6 线程  +' stepper replacing Qt's boxy QSpinBox."""

    valueChanged = Signal(int)

    def __init__(
        self,
        minimum: int = 1,
        maximum: int = 16,
        value: int = 6,
        suffix: str = " 线程",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("stepperBox")
        self.setFixedHeight(36)
        self.setFixedWidth(148)

        self._min = minimum
        self._max = maximum
        self._value = value
        self._suffix = suffix

        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 3, 4, 3)
        layout.setSpacing(4)

        self._minus_btn = _StepperIconButton("-", self)
        self._minus_btn.clicked.connect(lambda: self.setValue(self._value - 1))

        self._val_label = QLabel()
        self._val_label.setObjectName("stepperValue")
        self._val_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._plus_btn = _StepperIconButton("+", self)
        self._plus_btn.clicked.connect(lambda: self.setValue(self._value + 1))

        layout.addWidget(self._minus_btn)
        layout.addWidget(self._val_label, stretch=1)
        layout.addWidget(self._plus_btn)
        self._sync_ui()

    def value(self) -> int:
        return self._value

    def setValue(self, val: int) -> None:
        clamped = max(self._min, min(int(val), self._max))
        if clamped != self._value:
            self._value = clamped
            self._sync_ui()
            self.valueChanged.emit(self._value)
        else:
            self._sync_ui()

    def _sync_ui(self) -> None:
        self._val_label.setText(f"{self._value}{self._suffix}")
        self._minus_btn.setEnabled(self._value > self._min)
        self._plus_btn.setEnabled(self._value < self._max)


class EmptyStateWidget(QWidget):
    """Illustrated empty state with custom vector art and concise guidance."""

    def __init__(
        self,
        svg_name: str,
        title: str,
        subtitle: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._svg_name = svg_name

        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(10)

        self._art_label = QLabel()
        self._art_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._title_label = QLabel(title)
        self._title_label.setObjectName("videoTitle")
        self._title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._sub_label = QLabel(subtitle)
        self._sub_label.setObjectName("subtitle")
        self._sub_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._sub_label.setWordWrap(True)
        self._sub_label.setMinimumWidth(420)
        self._sub_label.setMaximumWidth(560)

        layout.addWidget(self._art_label)
        layout.addWidget(self._title_label)
        layout.addWidget(self._sub_label)

    def apply_theme(self, theme: ThemePalette) -> None:
        pix = render_svg_pixmap(self._svg_name, size=82, color=theme.text_muted, accent=theme.accent, card=theme.card_bg)
        self._art_label.setPixmap(pix)


class DownloadTaskCard(QFrame):
    """Visual card representing a queued, downloading, completed, or failed task."""

    cancel_requested = Signal(str)
    retry_requested = Signal(str)
    reveal_requested = Signal(str)
    remove_requested = Signal(str)
    details_requested = Signal(str)

    def __init__(self, task: DownloadTask, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.task_id = task.task_id
        self.setObjectName("card")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(6)

        # Row 1: status pill + title + action buttons
        top = QHBoxLayout()
        top.setSpacing(8)

        self._status_pill = QLabel()
        self._title_lbl = QLabel()
        self._title_lbl.setObjectName("sectionTitle")
        self._title_lbl.setWordWrap(False)

        self._action_btn_1 = QPushButton()
        self._action_btn_1.setFixedHeight(28)
        self._action_btn_1.setCursor(Qt.CursorShape.PointingHandCursor)

        self._action_btn_2 = QPushButton()
        self._action_btn_2.setFixedHeight(28)
        self._action_btn_2.setCursor(Qt.CursorShape.PointingHandCursor)

        top.addWidget(self._status_pill)
        top.addWidget(self._title_lbl, stretch=1)
        top.addWidget(self._action_btn_1)
        top.addWidget(self._action_btn_2)
        layout.addLayout(top)

        # Row 2: subtitle (URL / filepath / stats)
        self._sub_lbl = QLabel()
        self._sub_lbl.setObjectName("metaText")
        self._sub_lbl.setWordWrap(True)
        layout.addWidget(self._sub_lbl)

        # Row 3: progress bar (shown only while downloading)
        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setTextVisible(False)
        self._progress.setFixedHeight(7)
        layout.addWidget(self._progress)

        # Row 4: error banner (shown only when failed, theme-aware WCAG AA contrast)
        self._error_lbl = QLabel()
        self._error_lbl.setObjectName("errorText")
        self._error_lbl.setWordWrap(True)
        layout.addWidget(self._error_lbl)

        self._action_btn_1.clicked.connect(self._on_btn1)
        self._action_btn_2.clicked.connect(self._on_btn2)
        self._mode = ""
        self.update_task(task)

    def _on_btn1(self) -> None:
        if self._mode == "downloading":
            self.cancel_requested.emit(self.task_id)
        elif self._mode == "queued":
            self.remove_requested.emit(self.task_id)
        elif self._mode == "done":
            self.reveal_requested.emit(self.task_id)
        elif self._mode == "failed":
            self.details_requested.emit(self.task_id)
        elif self._mode == "cancelled":
            self.retry_requested.emit(self.task_id)

    def _on_btn2(self) -> None:
        if self._mode == "failed":
            self.retry_requested.emit(self.task_id)
        elif self._mode in {"done", "cancelled"}:
            self.remove_requested.emit(self.task_id)

    def update_task(self, task: DownloadTask) -> None:
        self._mode = task.status
        type_tag = {"video": "视频", "audio": "音频", "images": "图片集"}.get(task.media_type, "文件")
        short_title = task.title if len(task.title) <= 58 else f"{task.title[:55]}..."
        self._title_lbl.setText(f"[{type_tag}] {short_title}")

        status_cfg = {
            "queued": ("排队中", "badgePill"),
            "downloading": (f"下载中 {task.percent:.0f}%", "versionPill"),
            "done": ("已完成", "statusOkPill"),
            "failed": ("下载失败", "statusErrorPill"),
            "cancelled": ("已取消", "badgePill"),
        }
        pill_text, pill_obj = status_cfg.get(task.status, ("未知", "badgePill"))
        self._status_pill.setText(pill_text)
        self._status_pill.setObjectName(pill_obj)
        self._status_pill.style().unpolish(self._status_pill)
        self._status_pill.style().polish(self._status_pill)

        self._progress.setVisible(task.status == "downloading")
        if task.status == "downloading":
            self._progress.setValue(int(task.percent))

        self._error_lbl.setVisible(task.status == "failed" and bool(task.error_message))
        if task.status == "failed" and task.error_message:
            first_line = task.error_message.splitlines()[0]
            if len(first_line) > 110:
                first_line = f"{first_line[:107]}..."
            self._error_lbl.setText(f"失败原因：{first_line}")

        if task.status == "downloading":
            self._sub_lbl.setText(task.stats_text or task.url)
            self._action_btn_1.setText("取消")
            self._action_btn_1.setObjectName("dangerButton")
            self._action_btn_1.setVisible(True)
            self._action_btn_2.setVisible(False)
        elif task.status == "queued":
            self._sub_lbl.setText(task.url)
            self._action_btn_1.setText("移除")
            self._action_btn_1.setObjectName("")
            self._action_btn_1.setVisible(True)
            self._action_btn_2.setVisible(False)
        elif task.status == "done":
            sub = f"{task.filepath}   ·   {task.timestamp}" if task.filepath else task.timestamp
            self._sub_lbl.setText(sub)
            self._action_btn_1.setText("在 Finder 中显示")
            self._action_btn_1.setObjectName("")
            self._action_btn_1.setVisible(bool(task.filepath))
            self._action_btn_2.setText("移除")
            self._action_btn_2.setObjectName("ghostButton")
            self._action_btn_2.setVisible(True)
        elif task.status == "failed":
            self._sub_lbl.setText(task.url or task.timestamp)
            self._action_btn_1.setText("查看详情")
            self._action_btn_1.setObjectName("")
            self._action_btn_1.setVisible(True)
            self._action_btn_2.setText("重试")
            self._action_btn_2.setObjectName("primaryButton")
            self._action_btn_2.setVisible(task.request is not None)
        else:
            self._sub_lbl.setText(task.url or task.timestamp)
            self._action_btn_1.setText("重试")
            self._action_btn_1.setObjectName("")
            self._action_btn_1.setVisible(task.request is not None)
            self._action_btn_2.setText("移除")
            self._action_btn_2.setObjectName("ghostButton")
            self._action_btn_2.setVisible(True)

        for btn in (self._action_btn_1, self._action_btn_2):
            btn.style().unpolish(btn)
            btn.style().polish(btn)
