import base64
from datetime import datetime
import os
import re
import tempfile
import time
from typing import Dict, List, Optional, Tuple
from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QPointF,
    QMimeData,
    QPropertyAnimation,
    QRectF,
    Qt,
    Signal,
)
from PySide6.QtGui import QColor, QImage, QKeyEvent, QPainter, QPaintEvent, QPixmap, QRadialGradient
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from app.models import SUPPORTED_MODELS, ChatMessage
from app.theme_m3 import get_theme_tokens


def attach_glass_shadow(widget: QWidget, blur: int = 34, y_offset: int = 10, alpha: int = 42) -> None:
    """No-op on Qt6 Wayland/ScrollArea containers to avoid QWidgetEffectSourcePrivate painter crashes."""
    _ = (widget, blur, y_offset, alpha)


def fade_in_widget(widget: QWidget, duration_ms: int = 200) -> None:
    """No-op to prevent nested QGraphicsOpacityEffect crashes with QWebEngineView and QScrollArea."""
    _ = (widget, duration_ms)


class AmbientBackdropWidget(QWidget):
    """Paints smooth, banding-free luminous radial gradients behind translucent UI layers."""

    def __init__(self, mode: str = "dark", palette_id: str = "ocean", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._mode = mode
        self._palette_id = palette_id

    def set_theme(self, mode: str, palette_id: str) -> None:
        self._mode = mode
        self._palette_id = palette_id
        self.update()

    def _render(self, w: int, h: int) -> QPixmap:
        """Soft colour glow from the chosen palette, drawn small and scaled up smoothly (no banding, almost free)."""
        t = get_theme_tokens(self._mode, self._palette_id)
        dark = t["dark"] == "1"
        sw, sh = max(8, w // 6), max(8, h // 6)
        pm = QPixmap(sw, sh)
        pm.fill(QColor(t["canvas_bg"]))
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        big = float(max(sw, sh))

        def glow(cx: float, cy: float, radius: float, rgb: str, alpha: float) -> None:
            r, g, b = (int(x) for x in rgb.split(","))
            grad = QRadialGradient(QPointF(cx, cy), radius)
            for pos, k in ((0.0, 1.0), (0.35, 0.55), (0.7, 0.18), (1.0, 0.0)):
                grad.setColorAt(pos, QColor(r, g, b, int(255 * alpha * k)))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(grad)
            p.drawRect(0, 0, sw, sh)

        glow(sw * 0.10, sh * -0.02, big * 0.85, t["orb_a_rgb"], 0.30 if dark else 0.22)
        glow(sw * 0.98, sh * 1.02, big * 0.80, t["orb_b_rgb"], 0.22 if dark else 0.16)
        p.end()
        return pm

    def paintEvent(self, event: QPaintEvent) -> None:
        w, h = max(1, self.width()), max(1, self.height())
        key = (w // 6, h // 6, self._mode, self._palette_id)
        if getattr(self, "_cache_key", None) != key:
            self._cache = self._render(w, h)
            self._cache_key = key
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawPixmap(self.rect(), self._cache)
        painter.end()


class AppleToggleSwitch(QWidget):
    toggled = Signal(bool)

    def __init__(self, checked: bool = False, accent_color: str = "#0071E3", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._checked = checked
        self._accent = QColor(accent_color)
        self._knob_x = 20.0 if checked else 2.0
        self.setFixedSize(42, 24)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._anim = QPropertyAnimation(self, b"knob_x", self)
        self._anim.setDuration(170)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def get_knob_x(self) -> float:
        return self._knob_x

    def set_knob_x(self, val: float) -> None:
        self._knob_x = val
        self.update()

    knob_x = Property(float, get_knob_x, set_knob_x)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, checked: bool) -> None:
        self._checked = checked
        self._anim.stop()
        self._anim.setStartValue(self._knob_x)
        self._anim.setEndValue(20.0 if checked else 2.0)
        self._anim.start()

    def mouseReleaseEvent(self, event: object) -> None:
        self.setChecked(not self._checked)
        self.toggled.emit(self._checked)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track_color = self._accent if self._checked else QColor(142, 142, 147, 95)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track_color)
        painter.drawRoundedRect(QRectF(0, 0, self.width(), self.height()), 12, 12)
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawEllipse(QRectF(self._knob_x, 2.0, 20.0, 20.0))
        painter.end()


class PromptTextEdit(QTextEdit):
    submit_requested = Signal()
    files_attached = Signal(list)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.send_on_enter: bool = True
        self.setAcceptDrops(True)

    def canInsertFromMimeData(self, source: QMimeData) -> bool:
        return source.hasImage() or source.hasUrls() or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source: QMimeData) -> None:
        """Paste or drop images/files -> they become attachments (with preview) instead of text."""
        if source.hasUrls():
            paths = [u.toLocalFile() for u in source.urls() if u.isLocalFile() and os.path.isfile(u.toLocalFile())]
            if paths:
                self.files_attached.emit(paths)
                return
        if source.hasImage():
            img = source.imageData()
            if isinstance(img, QImage) and not img.isNull():
                out = os.path.join(tempfile.gettempdir(), f"nexus_paste_{int(time.time() * 1000)}.png")
                if img.save(out, "PNG"):
                    self.files_attached.emit([out])
                    return
        super().insertFromMimeData(source)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if (
            self.send_on_enter
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        ):
            event.accept()
            self.submit_requested.emit()
            return
        super().keyPressEvent(event)


def _format_duration_seconds(duration_ms: Optional[int]) -> str:
    if not duration_ms or duration_ms <= 0:
        return ""
    if duration_ms < 1000:
        return f"0.{max(1, duration_ms // 10):02d}s"
    return f"{duration_ms / 1000.0:.2f}s"


class ProcessStepsDisclosure(QWidget):
    """Collapsible Claude-style reasoning/execution step disclosure with response time."""

    def __init__(
        self,
        steps: List[Dict[str, object]],
        duration_ms: Optional[int] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._expanded = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 2)
        layout.setSpacing(4)

        summary_text = (
            str(steps[-1].get("label", "Completed"))
            if len(steps) == 1
            else f"{len(steps)} steps · {steps[-1].get('label', 'Completed')}"
        )
        dur_str = _format_duration_seconds(duration_ms)
        if dur_str:
            summary_text = f"{summary_text} · {dur_str}"

        self.toggle_btn = QPushButton(f"›  {summary_text}")
        self.toggle_btn.setObjectName("GhostIconBtn")
        self.toggle_btn.setStyleSheet("text-align: left; font-size: 12px; padding: 3px 6px;")
        self.toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_btn.clicked.connect(lambda: self._toggle(summary_text))
        layout.addWidget(self.toggle_btn)

        self.detail_card = QFrame()
        self.detail_card.setObjectName("SubtleCard")
        self.detail_card.setVisible(False)
        dl = QVBoxLayout(self.detail_card)
        dl.setContentsMargins(12, 8, 12, 8)
        dl.setSpacing(5)

        for idx, step in enumerate(steps):
            row = QHBoxLayout()
            row.setSpacing(8)
            lbl = QLabel(str(step.get("label", "")))
            lbl.setWordWrap(True)
            lbl.setStyleSheet("font-size: 11.5px; font-weight: 500;")
            row.addWidget(lbl, 1)

            detail = str(step.get("detail", "") or "")
            if detail:
                det_lbl = QLabel(detail)
                det_lbl.setObjectName("MutedLabel")
                det_lbl.setStyleSheet("font-size: 11px;")
                row.addWidget(det_lbl)

            st_dur = step.get("duration_ms")
            if isinstance(st_dur, (int, float)) and st_dur > 0:
                t_lbl = QLabel(_format_duration_seconds(int(st_dur)))
                t_lbl.setObjectName("MutedLabel")
                t_lbl.setStyleSheet("font-size: 11px;")
                row.addWidget(t_lbl)

            dl.addLayout(row)
            if idx < len(steps) - 1:
                sep = QFrame()
                sep.setFrameShape(QFrame.Shape.HLine)
                sep.setStyleSheet("background: rgba(148,163,184,0.16); max-height: 1px;")
                dl.addWidget(sep)

        layout.addWidget(self.detail_card)

    def _toggle(self, summary_text: str) -> None:
        self._expanded = not self._expanded
        self.detail_card.setVisible(self._expanded)
        self.toggle_btn.setText(f"{'⌄' if self._expanded else '›'}  {summary_text}")


def _format_msg_time(ts: Optional[float]) -> str:
    if not ts:
        return ""
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%H:%M")
    except Exception:
        return ""


def _resolve_model_display_name(model_id: Optional[str], provider: Optional[str]) -> str:
    if model_id:
        for m in SUPPORTED_MODELS:
            if m.id == model_id:
                return m.display_name
        if model_id.startswith("local:"):
            return model_id.split(":", 2)[-1]
        if model_id.startswith("cli:"):
            parts = model_id.split(":", 2)
            base = {"claude": "Claude CLI", "antigravity": "Antigravity (agy)", "chatgpt": "ChatGPT CLI (Codex)"}.get(parts[1], parts[1])
            return f"{base} · {parts[2]}" if len(parts) > 2 and parts[1] == "claude" else (parts[2] if len(parts) > 2 else base)
        return model_id
    if provider:
        return str(provider).capitalize()
    return "AI Assistant"


class GlassMessageWidget(QWidget):
    retry_requested = Signal(int, str)

    def __init__(
        self,
        msg: ChatMessage,
        animate: bool = False,
        msg_index: int = -1,
        font_size: str = "medium",
        show_route_badge: bool = True,
        retry_targets: Optional[List[Tuple[str, str]]] = None,
        user_name: str = "You",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        _ = animate
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        text_pt = "13px" if font_size == "small" else ("16px" if font_size == "large" else "14px")
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 4, 0, 4)
        outer.setSpacing(12)

        msg_time = _format_msg_time(msg.timestamp)

        if msg.role == "user":
            outer.addStretch(1)
            bubble = QFrame()
            bubble.setObjectName("UserBubble")
            bubble.setMinimumWidth(140)
            bubble.setMaximumWidth(620)
            bubble.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
            bl = QVBoxLayout(bubble)
            bl.setContentsMargins(16, 10, 16, 11)
            bl.setSpacing(4)

            hdr = QHBoxLayout()
            hdr.setSpacing(8)
            sender_lbl = QLabel(user_name.strip() or "You")
            sender_lbl.setStyleSheet("font-size: 11.5px; font-weight: 700;")
            hdr.addWidget(sender_lbl)
            hdr.addStretch(1)
            if msg_time:
                t_lbl = QLabel(msg_time)
                t_lbl.setObjectName("MutedLabel")
                t_lbl.setStyleSheet("font-size: 10.5px;")
                hdr.addWidget(t_lbl)
            bl.addLayout(hdr)

            lbl = QLabel(msg.content)
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            lbl.setStyleSheet(f"font-size: {text_pt}; line-height: 1.5;")
            bl.addWidget(lbl)
            outer.addWidget(bubble)
        else:
            bubble = QFrame()
            bubble.setObjectName("AssistantBubble")
            bubble.setMinimumWidth(120)
            bubble.setMaximumWidth(760)
            bubble.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
            bl = QVBoxLayout(bubble)
            bl.setContentsMargins(16, 12, 16, 12)
            bl.setSpacing(8)

            top_meta = QHBoxLayout()
            top_meta.setSpacing(8)

            ai_display_name = _resolve_model_display_name(msg.model_id, msg.provider)
            sender_lbl = QLabel(ai_display_name)
            sender_lbl.setStyleSheet("font-size: 12px; font-weight: 700;")
            if show_route_badge and (msg.route_reason or msg.handoff_note):
                sender_lbl.setToolTip(str(msg.route_reason or msg.handoff_note))
            top_meta.addWidget(sender_lbl)

            meta_parts: List[str] = []
            if msg_time:
                meta_parts.append(msg_time)
            dur_str = _format_duration_seconds(msg.duration_ms)
            if dur_str:
                meta_parts.append(dur_str)
            if msg.tokens_used:
                meta_parts.append(f"{msg.tokens_used:,} tok")
            if meta_parts:
                meta_lbl = QLabel(" · ".join(meta_parts))
                meta_lbl.setObjectName("MutedLabel")
                meta_lbl.setStyleSheet("font-size: 11px; font-weight: 600;")
                top_meta.addWidget(meta_lbl)

            top_meta.addStretch(1)

            if msg_index >= 0 and retry_targets:
                retry_combo = QComboBox()
                retry_combo.setObjectName("ModelPillCombo")
                retry_combo.addItem("Retry with...", "")
                for pid, label in retry_targets:
                    if pid != msg.provider:
                        retry_combo.addItem(label, pid)

                def _on_retry(idx: int) -> None:
                    target = retry_combo.itemData(idx)
                    if target:
                        retry_combo.setCurrentIndex(0)
                        self.retry_requested.emit(msg_index, str(target))

                retry_combo.currentIndexChanged.connect(_on_retry)
                top_meta.addWidget(retry_combo)

            bl.addLayout(top_meta)

            if msg.process_steps:
                bl.addWidget(ProcessStepsDisclosure(msg.process_steps, msg.duration_ms))

            if msg.image_b64:
                bl.addWidget(self._build_image_card(msg.image_b64, msg.image_prompt or "Generated Image"))

            segments = re.split(r"(```[a-zA-Z0-9_-]*\n[\s\S]*?```)", msg.content)
            for seg in segments:
                if seg.startswith("```") and seg.endswith("```"):
                    lines = seg[3:-3].split("\n", 1)
                    lang = lines[0].strip() or "code"
                    code_body = (lines[1] if len(lines) > 1 else "").rstrip()
                    bl.addWidget(self._build_code_card(lang, code_body))
                elif seg.strip():
                    text_lbl = QLabel(seg.strip())
                    text_lbl.setWordWrap(True)
                    text_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                    text_lbl.setStyleSheet(f"font-size: {text_pt}; line-height: 1.55;")
                    bl.addWidget(text_lbl)

            outer.addWidget(bubble)
            outer.addStretch(1)

    def _build_image_card(self, image_b64: str, caption: str) -> QFrame:
        card = QFrame()
        card.setObjectName("SubtleCard")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(12, 12, 12, 12)
        cl.setSpacing(8)

        raw_bytes = base64.b64decode(image_b64)
        img = QImage.fromData(raw_bytes)
        pix = QPixmap.fromImage(img)
        img_lbl = QLabel()
        if not pix.isNull():
            img_lbl.setPixmap(
                pix.scaledToWidth(min(460, pix.width()), Qt.TransformationMode.SmoothTransformation)
            )
        else:
            img_lbl.setText("Image preview unavailable")
        cl.addWidget(img_lbl)

        bar = QHBoxLayout()
        cap_lbl = QLabel(caption)
        cap_lbl.setObjectName("MutedLabel")
        cap_lbl.setWordWrap(True)
        bar.addWidget(cap_lbl, 1)

        save_btn = QPushButton("Save Image")
        save_btn.setObjectName("ChipBtn")

        def _save_img() -> None:
            path, _ = QFileDialog.getSaveFileName(
                self, "Save Generated Image", "gemini-generated.png", "PNG Images (*.png)"
            )
            if path:
                with open(path, "wb") as f:
                    f.write(raw_bytes)

        save_btn.clicked.connect(_save_img)
        bar.addWidget(save_btn)
        cl.addLayout(bar)
        return card

    def _build_code_card(self, lang: str, code: str) -> QFrame:
        card = QFrame()
        card.setObjectName("CodeCard")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 10, 14, 12)
        cl.setSpacing(6)

        bar = QHBoxLayout()
        lang_lbl = QLabel(lang)
        lang_lbl.setStyleSheet("color: #A1A1AA; font-family: monospace; font-size: 11px;")
        copy_btn = QPushButton("Copy")
        copy_btn.setStyleSheet(
            "background: rgba(255,255,255,0.08); color: #E4E4E7; border: none; "
            "border-radius: 7px; padding: 3px 10px; font-size: 11px;"
        )

        def _copy() -> None:
            QApplication.clipboard().setText(code)
            copy_btn.setText("Copied")

        copy_btn.clicked.connect(_copy)
        bar.addWidget(lang_lbl)
        bar.addStretch(1)
        bar.addWidget(copy_btn)
        cl.addLayout(bar)

        code_lbl = QLabel(code)
        code_lbl.setWordWrap(True)
        code_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        code_lbl.setStyleSheet("color: #F4F4F5; font-family: monospace; font-size: 12.5px;")
        cl.addWidget(code_lbl)
        return card
