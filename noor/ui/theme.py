"""Jetons de design (couleurs, rayons, typo) et feuille de style Qt.

Aucune couleur n'est codee en dur ailleurs : tout passe par ce module.
"""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPixmap

FONT_FAMILY = "Segoe UI Variable Text"
FONT_FALLBACK = "Segoe UI"

# Palette sombre iOS
BG = "#000000"
SURFACE = "#1C1C1E"        # secondarySystemBackground / groupes
SURFACE_2 = "#2C2C2E"      # tertiaire / champs
SURFACE_3 = "#3A3A3C"      # remplissages
SEPARATOR_HEX = "#38383A"
TEXT = "#FFFFFF"
TEXT_2 = "#98989F"         # secondaryLabel
TEXT_3 = "#636366"
BUBBLE_IN = "#26262A"      # bulle recue (iMessage sombre)
SEPARATOR = "rgba(84,84,88,0.6)"
GREEN = "#30D158"
RED = "#FF453A"
ORANGE = "#FF9F0A"


def app_font(size: float = 10.5, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    f = QFont(FONT_FAMILY)
    if not f.exactMatch():
        f = QFont(FONT_FALLBACK)
    f.setPointSizeF(size)
    f.setWeight(weight)
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return f


def circular_pixmap(path: str, size: int, device_ratio: float = 1.0) -> QPixmap:
    src = QPixmap(path)
    px = int(size * device_ratio)
    out = QPixmap(px, px)
    out.fill(Qt.GlobalColor.transparent)
    if src.isNull():
        return out
    src = src.scaled(px, px, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                     Qt.TransformationMode.SmoothTransformation)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    clip = QPainterPath()
    clip.addEllipse(QRectF(0, 0, px, px))
    p.setClipPath(clip)
    p.drawPixmap(int((px - src.width()) / 2), int((px - src.height()) / 2), src)
    p.end()
    out.setDevicePixelRatio(device_ratio)
    return out


def apply_palette(app) -> None:
    """Style Fusion + palette sombre : les boites de dialogue restent lisibles."""
    from PySide6.QtGui import QPalette  # noqa: PLC0415

    app.setStyle("Fusion")
    pal = QPalette()
    roles = {
        QPalette.ColorRole.Window: SURFACE, QPalette.ColorRole.WindowText: TEXT,
        QPalette.ColorRole.Base: SURFACE_2, QPalette.ColorRole.AlternateBase: SURFACE,
        QPalette.ColorRole.Text: TEXT, QPalette.ColorRole.Button: SURFACE_2,
        QPalette.ColorRole.ButtonText: TEXT, QPalette.ColorRole.ToolTipBase: SURFACE_2,
        QPalette.ColorRole.ToolTipText: TEXT, QPalette.ColorRole.PlaceholderText: TEXT_2,
        QPalette.ColorRole.BrightText: RED,
    }
    for role, col in roles.items():
        pal.setColor(role, QColor(col))
    pal.setColor(QPalette.ColorRole.Highlight, QColor("#0A84FF"))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("white"))
    app.setPalette(pal)


def with_alpha(color: str, alpha: float) -> str:
    c = QColor(color)
    return f"rgba({c.red()},{c.green()},{c.blue()},{alpha:.3f})"


def stylesheet(accent: str) -> str:
    acc = QColor(accent)
    acc_hover = acc.lighter(112).name()
    return f"""
    * {{ color: {TEXT}; font-family: "{FONT_FAMILY}", "{FONT_FALLBACK}"; font-size: 10pt; outline: none; }}
    QWidget#Panel {{ background: transparent; }}
    QLabel#Muted, QLabel#RowSubtitle {{ color: {TEXT_2}; font-size: 9pt; }}
    QLabel#Title {{ font-size: 17pt; font-weight: 700; }}
    QFrame#StudyCard {{ background: {SURFACE}; border-radius: 18px; border: 1px solid {SEPARATOR_HEX}; }}
    QLabel#StudyFront {{ font-size: 15pt; font-weight: 600; }}
    QLabel#StudyBack {{ font-size: 12pt; color: {TEXT_2}; }}
    QLabel#PageTitle {{ font-size: 17pt; font-weight: 700; padding: 6px 0 0 16px; }}
    QLabel#GroupTitle {{ color: {TEXT_2}; font-size: 8.5pt; }}
    QLabel#GroupFooter {{ color: {TEXT_2}; font-size: 8.5pt; }}
    QLabel#RowTitle {{ font-size: 10pt; }}

    QFrame#Group {{ background: {SURFACE}; border-radius: 12px; }}
    QFrame#Separator {{ background: {SEPARATOR}; border: none; }}
    QFrame#Card {{ background: {SURFACE}; border-radius: 16px; }}

    QPushButton {{
        background: {SURFACE_2}; border: none; border-radius: 10px; padding: 7px 14px; font-size: 10pt;
    }}
    QPushButton:hover {{ background: {SURFACE_3}; }}
    QPushButton:pressed {{ background: #48484A; }}
    QPushButton:disabled {{ color: {TEXT_3}; }}
    QPushButton#Accent {{ background: {accent}; color: white; font-weight: 600; }}
    QPushButton#Accent:hover {{ background: {acc_hover}; }}
    QPushButton#Danger {{ background: {with_alpha(RED, 0.16)}; color: {RED}; font-weight: 600; }}
    QPushButton#Plain {{ background: transparent; color: {accent}; padding: 4px 6px; }}
    QPushButton#Plain:hover {{ color: {acc_hover}; }}
    QPushButton#Ghost {{ background: transparent; color: {TEXT_2}; padding: 3px 8px; border-radius: 8px;
                         font-size: 8.5pt; }}
    QPushButton#Ghost:hover {{ background: rgba(255,255,255,0.08); color: {TEXT}; }}
    QPushButton#Suggestion {{ background: {SURFACE}; border-radius: 14px; padding: 10px 16px; text-align: left;
                              color: {TEXT}; }}
    QPushButton#Suggestion:hover {{ background: {SURFACE_2}; }}

    QFrame#Segmented {{ background: {SURFACE}; border-radius: 9px; }}
    QPushButton#Segment {{ background: transparent; border-radius: 7px; padding: 4px 12px; color: {TEXT_2};
                           font-size: 9pt; font-weight: 600; }}
    QPushButton#Segment:hover {{ color: {TEXT}; }}
    QPushButton#Segment:checked {{ background: #636366; color: {TEXT}; }}

    QPushButton#Send {{ border-radius: 15px; min-width: 30px; max-width: 30px; min-height: 30px; max-height: 30px;
                        padding: 0; background: {accent}; color: white; font-size: 12pt; font-weight: 800; }}
    QPushButton#Send:disabled {{ background: {SURFACE_3}; color: {TEXT_3}; }}
    QPushButton#StopBtn {{ border-radius: 15px; min-width: 30px; max-width: 30px; min-height: 30px; max-height: 30px;
                           padding: 0; background: {TEXT}; color: black; font-size: 9pt; font-weight: 800; }}

    QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
        background: {SURFACE_2}; border: none; border-radius: 10px; padding: 7px 10px;
        selection-background-color: {accent};
    }}
    QLineEdit#Search {{ background: {SURFACE}; padding: 8px 12px; }}
    QComboBox {{ combobox-popup: 0; }}
    QComboBox::drop-down {{ border: none; width: 22px; }}
    QComboBox QAbstractItemView {{ background: {SURFACE_2}; border: none; border-radius: 10px; padding: 4px;
                                   selection-background-color: {accent}; }}
    QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{
        width: 0; border: none; }}

    QFrame#ComposerBox {{ background: {SURFACE}; border: 1px solid {SEPARATOR_HEX}; border-radius: 21px; }}
    QPlainTextEdit#Composer {{ background: transparent; border: none; padding: 4px 2px; font-size: 10.5pt; }}

    QListWidget {{ background: transparent; border: none; }}
    QListWidget::item {{ padding: 9px 10px; border-radius: 10px; margin: 1px 0; color: {TEXT}; }}
    QListWidget::item:hover {{ background: rgba(255,255,255,0.05); }}
    QListWidget::item:selected {{ background: {SURFACE_2}; }}
    QListWidget#Nav::item {{ padding: 7px 8px; }}
    QListWidget#Nav::item:selected {{ background: {accent}; }}
    QListWidget#Boxed {{ background: {SURFACE_2}; border-radius: 10px; padding: 4px; }}

    QScrollArea {{ background: transparent; border: none; }}
    QScrollArea > QWidget > QWidget {{ background: transparent; }}
    QDialog, QMessageBox, QInputDialog {{ background: {SURFACE}; }}
    QScrollBar:vertical {{ background: transparent; width: 7px; margin: 6px 1px; }}
    QScrollBar::handle:vertical {{ background: rgba(255,255,255,0.18); border-radius: 3px; min-height: 30px; }}
    QScrollBar::handle:vertical:hover {{ background: rgba(255,255,255,0.32); }}
    QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{
        background: none; height: 0; }}

    QSlider {{ min-height: 26px; }}
    QSlider::groove:horizontal {{ height: 4px; background: {SURFACE_3}; border-radius: 2px; }}
    QSlider::sub-page:horizontal {{ background: {accent}; border-radius: 2px; }}
    QSlider::handle:horizontal {{ background: white; width: 24px; height: 24px; margin: -10px 0; border-radius: 12px; }}

    QMenu {{ background: {SURFACE_2}; border: 1px solid {SEPARATOR_HEX}; border-radius: 12px; padding: 6px; }}
    QMenu::item {{ padding: 8px 22px; border-radius: 7px; }}
    QMenu::item:selected {{ background: {accent}; }}
    QMenu::separator {{ height: 1px; background: {SEPARATOR}; margin: 4px 8px; }}
    QToolTip {{ background: {SURFACE_2}; color: {TEXT}; border: none; border-radius: 8px; padding: 6px 9px; }}

    QPushButton#RoundAdd {{ border-radius: 13px; min-width: 26px; max-width: 26px; min-height: 26px;
                            max-height: 26px; padding: 0 0 2px 0; background: {SURFACE_2}; color: {accent};
                            font-size: 14pt; font-weight: 600; }}
    QPushButton#RoundAdd:hover {{ background: {SURFACE_3}; }}
    QPushButton#Chip {{ background: {SURFACE_2}; border-radius: 13px; padding: 5px 12px; font-size: 9pt; }}
    QPushButton#Chip:hover {{ background: {SURFACE_3}; }}
    """
