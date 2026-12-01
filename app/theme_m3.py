from dataclasses import dataclass
from typing import Dict
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication


@dataclass(frozen=True)
class M3Palette:
    id: str
    name: str
    primary_light: str
    primary_container_light: str
    on_primary_container_light: str
    primary_dark: str
    primary_container_dark: str
    on_primary_container_dark: str
    canvas_light: str
    canvas_dark: str
    orb_a_rgba: tuple[int, int, int]
    orb_b_rgba: tuple[int, int, int]


M3_PALETTES: Dict[str, M3Palette] = {
    "ocean": M3Palette("ocean", "Apple Blue", "#0071E3", "rgba(0, 113, 227, 0.14)", "#004999", "#3B82F6", "rgba(59, 130, 246, 0.22)", "#DBEAFE", "#EEF3FA", "#0B0E14", (59, 130, 246), (14, 165, 233)),
    "sage": M3Palette("sage", "Emerald", "#15803D", "rgba(21, 128, 61, 0.14)", "#14532D", "#34D399", "rgba(52, 211, 153, 0.20)", "#D1FAE5", "#EDF6F0", "#09120E", (34, 197, 94), (20, 184, 166)),
    "amethyst": M3Palette("amethyst", "Iris Violet", "#5E5CE6", "rgba(94, 92, 230, 0.14)", "#312E81", "#8B89FF", "rgba(139, 137, 255, 0.22)", "#E0E7FF", "#F4EFFA", "#0F0C17", (139, 92, 246), (217, 70, 239)),
    "terracotta": M3Palette("terracotta", "Claude Coral", "#C25E3E", "rgba(194, 94, 62, 0.14)", "#7C2D12", "#FB7185", "rgba(244, 63, 94, 0.22)", "#FFE4E6", "#FAF0EE", "#140C0D", (244, 63, 94), (249, 115, 22)),
    "amber": M3Palette("amber", "Warm Amber", "#B45309", "rgba(180, 83, 9, 0.14)", "#78350F", "#FBBF24", "rgba(251, 191, 36, 0.20)", "#FEF3C7", "#FAF3E9", "#13100A", (245, 158, 11), (234, 88, 12)),
    "slate": M3Palette("slate", "Monochrome", "#27272A", "rgba(39, 39, 42, 0.11)", "#18181B", "#E4E4E7", "rgba(228, 228, 231, 0.18)", "#F4F4F5", "#F0F1F4", "#0D0E10", (113, 113, 122), (82, 82, 91)),
}


def get_theme_tokens(mode: str, palette_id: str) -> Dict[str, str]:
    p = M3_PALETTES.get(palette_id, M3_PALETTES["ocean"])
    dark = mode == "dark"
    r1, g1, b1 = p.orb_a_rgba
    r2, g2, b2 = p.orb_b_rgba
    return {
        "dark": "1" if dark else "0",
        "canvas_bg": p.canvas_dark if dark else p.canvas_light,
        "sidebar_bg": "rgba(18, 19, 25, 0.58)" if dark else "rgba(248, 250, 253, 0.62)",
        "composer_bg": "rgba(30, 32, 40, 0.66)" if dark else "rgba(255, 255, 255, 0.74)",
        "surface": "#16171D" if dark else "#FFFFFF",
        "surface_alt": "#1F2129" if dark else "#E9EEF5",
        "surface_hover": "rgba(255, 255, 255, 0.08)" if dark else "rgba(15, 23, 42, 0.06)",
        "input_bg": "#1B1D24" if dark else "#FFFFFF",
        "prompt_inner_bg": "rgba(20, 22, 29, 0.82)" if dark else "#F8FAFC",
        "text": "#F4F4F6" if dark else "#0F172A",
        "text_muted": "#9CA3AF" if dark else "#475569",
        "border": "rgba(255, 255, 255, 0.13)" if dark else "rgba(15, 23, 42, 0.18)",
        "border_subtle": "rgba(255, 255, 255, 0.08)" if dark else "rgba(15, 23, 42, 0.11)",
        "primary": p.primary_dark if dark else p.primary_light,
        "on_primary": "#111318" if (dark and palette_id == "slate") else "#FFFFFF",
        "container": p.primary_container_dark if dark else p.primary_container_light,
        "on_container": p.on_primary_container_dark if dark else p.on_primary_container_light,
        "orb_a_rgb": f"{r1},{g1},{b1}",
        "orb_b_rgb": f"{r2},{g2},{b2}",
    }


def apply_qt_palette(app: QApplication, mode: str, palette_id: str) -> None:
    t = get_theme_tokens(mode, palette_id)
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(t["surface"]))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(t["text"]))
    pal.setColor(QPalette.ColorRole.Base, QColor(t["input_bg"]))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(t["surface_alt"]))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(t["surface"]))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(t["text"]))
    pal.setColor(QPalette.ColorRole.Text, QColor(t["text"]))
    pal.setColor(QPalette.ColorRole.Button, QColor(t["surface_alt"]))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(t["text"]))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(t["primary"]))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(t["on_primary"]))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(t["text_muted"]))
    app.setPalette(pal)


def build_m3_qss(
    mode: str,
    palette_id: str,
    font_size: str = "medium",
    font_family: str = "plus_jakarta",
) -> str:
    from app.models import FONT_OPTIONS

    t = get_theme_tokens(mode, palette_id)
    font_spec = next((f for f in FONT_OPTIONS if f.id == font_family), FONT_OPTIONS[0])
    base_pt = 12 if font_size == "small" else (15 if font_size == "large" else 13.5)
    prompt_pt = 13 if font_size == "small" else (16 if font_size == "large" else 14.5)
    return f"""
    * {{
        font-family: {font_spec.qss_family};
    }}

    QMainWindow {{
        background-color: {t["canvas_bg"]};
        color: {t["text"]};
    }}

    QDialog {{
        background-color: {t["surface"]};
        color: {t["text"]};
    }}

    QWidget {{
        color: {t["text"]};
        background-color: transparent;
    }}

    QLabel {{
        color: {t["text"]};
        background-color: transparent;
    }}

    QLabel#MutedLabel {{
        color: {t["text_muted"]};
    }}

    QLabel#SectionLabel {{
        color: {t["text_muted"]};
        font-size: 11px;
        font-weight: 600;
        padding: 4px 8px 2px 8px;
    }}

    QLabel#SectionTitle {{
        color: {t["text"]};
        font-size: 13px;
        font-weight: 700;
    }}

    QLabel#GreetingTitle {{
        color: {t["text"]};
        font-size: 34px;
        font-weight: 600;
        letter-spacing: -0.6px;
    }}

    QLabel#GreetingSub {{
        color: {t["text_muted"]};
        font-size: {base_pt}px;
        font-weight: 500;
    }}

    QLabel#AvatarBadge {{
        background-color: {t["primary"]};
        color: {t["on_primary"]};
        border-radius: 15px;
        font-size: 12px;
        font-weight: 700;
    }}

    QLabel#StatusPill {{
        background-color: {t["surface_alt"]};
        color: {t["text_muted"]};
        border: 1px solid {t["border"]};
        border-radius: 9px;
        padding: 3px 9px;
        font-size: 11px;
        font-weight: 600;
    }}

    QLabel#StatusPillOk {{
        background-color: {t["container"]};
        color: {t["on_container"]};
        border: 1px solid {t["primary"]};
        border-radius: 9px;
        padding: 3px 9px;
        font-size: 11px;
        font-weight: 600;
    }}

    QLabel#RouterBadge {{
        background-color: {t["container"]};
        color: {t["on_container"]};
        border: 1px solid {t["border"]};
        border-radius: 8px;
        padding: 2px 8px;
        font-size: 11px;
        font-weight: 600;
    }}

    QFrame#Sidebar {{
        background-color: {t["sidebar_bg"]};
        border-right: 1px solid {t["border_subtle"]};
    }}

    QFrame#TopBar {{
        background-color: transparent;
        border: none;
    }}

    QFrame#ComposerCapsule {{
        background-color: {t["composer_bg"]};
        border: 1px solid {t["border_subtle"]};
        border-radius: 28px;
    }}

    QFrame#OnboardingCard {{
        background-color: {t["composer_bg"]};
        border: 1px solid {t["border"]};
        border-radius: 26px;
    }}

    QFrame#AssistantBubble {{
        background-color: {t["composer_bg"]};
        border: 1px solid {t["border"]};
        border-radius: 18px;
    }}

    QFrame#UserBubble {{
        background-color: {t["container"]};
        border: 1px solid {t["border"]};
        border-radius: 18px;
    }}

    QFrame#CodeCard {{
        background-color: #131419;
        border: 1px solid rgba(255, 255, 255, 0.12);
        border-radius: 14px;
    }}

    QFrame#SubtleCard {{
        background-color: {t["surface_alt"]};
        border: 1px solid {t["border_subtle"]};
        border-radius: 16px;
    }}

    QWidget#SettingsSurface {{
        background-color: {t["surface"]};
        color: {t["text"]};
    }}

    QPushButton {{
        background-color: {t["surface_alt"]};
        color: {t["text"]};
        border: 1px solid {t["border_subtle"]};
        border-radius: 10px;
        padding: 7px 14px;
        font-size: 12.5px;
        font-weight: 600;
    }}

    QPushButton:hover {{
        background-color: {t["surface_hover"]};
        border-color: {t["border"]};
    }}

    QPushButton#PrimaryBtn {{
        background-color: {t["primary"]};
        color: {t["on_primary"]};
        border: none;
        border-radius: 14px;
        padding: 8px 18px;
        font-weight: 600;
    }}

    QPushButton#PrimaryBtn:hover {{
        opacity: 0.9;
    }}

    QPushButton#PrimaryBtn:disabled {{
        opacity: 0.4;
    }}

    QPushButton#SendCircleBtn {{
        background-color: {t["primary"]};
        color: {t["on_primary"]};
        border: none;
        border-radius: 16px;
        min-width: 34px;
        min-height: 34px;
        padding: 0px 14px;
        font-size: 12px;
        font-weight: 600;
    }}

    QPushButton#SendCircleBtn:disabled {{
        opacity: 0.35;
    }}

    QPushButton#SidebarNavBtn {{
        background-color: transparent;
        color: {t["text"]};
        border: none;
        border-radius: 10px;
        padding: 8px 10px;
        font-size: 13px;
        font-weight: 500;
        text-align: left;
    }}

    QPushButton#SidebarNavBtn:hover {{
        background-color: {t["surface_hover"]};
    }}

    QPushButton#SidebarNavBtn[active="true"] {{
        background-color: {t["surface_hover"]};
        font-weight: 600;
    }}

    QPushButton#GhostIconBtn {{
        background-color: transparent;
        color: {t["text_muted"]};
        border: none;
        border-radius: 10px;
        padding: 6px 10px;
        font-size: 12.5px;
        font-weight: 500;
    }}

    QPushButton#GhostIconBtn:hover {{
        background-color: {t["surface_hover"]};
        color: {t["text"]};
    }}

    QPushButton#DeleteChatBtn {{
        background-color: transparent;
        color: {t["text_muted"]};
        border: none;
        border-radius: 7px;
        padding: 2px 6px;
        font-size: 12px;
        font-weight: 700;
    }}

    QPushButton#DeleteChatBtn:hover {{
        background-color: rgba(239, 68, 68, 0.16);
        color: #ef4444;
    }}

    QPushButton#SuggestionChip {{
        background-color: {t["composer_bg"]};
        color: {t["text_muted"]};
        border: 1px solid {t["border"]};
        border-radius: 12px;
        padding: 7px 13px;
        font-size: 12px;
        font-weight: 500;
    }}

    QPushButton#SuggestionChip:hover {{
        background-color: {t["surface_hover"]};
        color: {t["text"]};
        border-color: {t["primary"]};
    }}

    QPushButton#ChipBtn {{
        background-color: {t["surface_alt"]};
        color: {t["text"]};
        border: 1px solid {t["border"]};
        border-radius: 10px;
        padding: 5px 11px;
        font-size: 11.5px;
        font-weight: 600;
    }}

    QPushButton#ChipBtn:hover {{
        background-color: {t["container"]};
        color: {t["on_container"]};
    }}

    QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QComboBox {{
        background-color: {t["input_bg"]};
        color: {t["text"]};
        border: 1px solid {t["border"]};
        border-radius: 11px;
        padding: 7px 11px;
        font-size: 12.5px;
        selection-background-color: {t["primary"]};
        selection-color: {t["on_primary"]};
    }}

    QLineEdit#SidebarSearch {{
        background-color: {t["surface_hover"]};
        border: 1px solid {t["border_subtle"]};
        border-radius: 10px;
        padding: 7px 10px;
        font-size: 12.5px;
        color: {t["text"]};
    }}

    QLineEdit#SidebarSearch:focus {{
        border: 1px solid {t["primary"]};
        background-color: {t["input_bg"]};
    }}

    QTextEdit#PromptBox {{
        background-color: {t["prompt_inner_bg"]};
        color: {t["text"]};
        border: 1px solid {t["border"]};
        border-radius: 14px;
        padding: 8px 10px;
        font-size: {prompt_pt}px;
    }}

    QTextEdit#PromptBox:focus {{
        border: 1.5px solid {t["primary"]};
    }}

    QComboBox#ModelPillCombo {{
        background-color: {t["surface_alt"]};
        border: 1px solid {t["border_subtle"]};
        border-radius: 10px;
        padding: 5px 10px;
        font-size: 12px;
        font-weight: 600;
        color: {t["text"]};
    }}

    QComboBox#ModelPillCombo:hover {{
        background-color: {t["surface_hover"]};
        border-color: {t["border"]};
    }}

    QComboBox::drop-down {{
        border: none;
        width: 20px;
    }}

    QComboBox QAbstractItemView {{
        background-color: {t["surface"]};
        color: {t["text"]};
        border: 1px solid {t["border"]};
        border-radius: 12px;
        selection-background-color: {t["container"]};
        selection-color: {t["on_container"]};
        padding: 4px;
    }}

    QListWidget {{
        background-color: transparent;
        border: none;
        outline: none;
    }}

    QListWidget::item {{
        color: {t["text"]};
        padding: 2px 2px;
        margin-bottom: 2px;
        border-radius: 9px;
        font-size: 12.5px;
    }}

    QListWidget::item:hover {{
        background-color: {t["surface_hover"]};
    }}

    QListWidget::item:selected {{
        background-color: {t["surface_hover"]};
        color: {t["text"]};
        font-weight: 600;
    }}

    QTabWidget::pane {{
        background-color: {t["surface"]};
        border: 1px solid {t["border_subtle"]};
        border-radius: 16px;
        padding: 14px;
        top: -1px;
    }}

    QTabBar::tab {{
        background-color: {t["surface_alt"]};
        color: {t["text_muted"]};
        border: 1px solid {t["border_subtle"]};
        border-bottom: none;
        border-top-left-radius: 10px;
        border-top-right-radius: 10px;
        padding: 8px 16px;
        margin-right: 4px;
        font-size: 12px;
        font-weight: 600;
    }}

    QTabBar::tab:selected {{
        background-color: {t["surface"]};
        color: {t["primary"]};
    }}

    QScrollArea, QScrollArea > QWidget, QScrollArea > QWidget > QWidget {{
        background-color: transparent;
        border: none;
    }}

    QScrollBar:vertical {{
        background: transparent;
        width: 6px;
        margin: 2px;
    }}

    QScrollBar::handle:vertical {{
        background: {t["border"]};
        border-radius: 3px;
        min-height: 24px;
    }}

    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
    }}

    QCheckBox {{
        color: {t["text"]};
        spacing: 8px;
        font-size: 12.5px;
    }}

    QCheckBox::indicator {{
        width: 16px;
        height: 16px;
        border-radius: 5px;
        border: 1px solid {t["border"]};
        background-color: {t["input_bg"]};
    }}

    QCheckBox::indicator:checked {{
        background-color: {t["primary"]};
        border-color: {t["primary"]};
    }}

    QMessageBox {{
        background-color: {t["surface"]};
        color: {t["text"]};
    }}
    """
