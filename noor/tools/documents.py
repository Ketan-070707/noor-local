"""Generation de documents : Word, Excel, PowerPoint, PDF.

Le contenu arrive sous forme de blocs structures (titre, paragraphe, liste, tableau, code),
ce qui donne des documents propres quel que soit le modèle utilise.
"""
from __future__ import annotations

import re
from pathlib import Path

from noor.tools.base import WRITE, Tool, ToolContext, ToolError, obj

BLOCKS_SCHEMA = {
    "type": "array",
    "description": ("Blocs du document dans l'ordre. type = heading (text, level 1-3) | paragraph (text) | "
                    "bullets (items) | numbered (items) | table (rows : liste de lignes, la 1re = en-tetes) | "
                    "code (text) | page_break. Le texte accepte **gras** et *italique*."),
    "items": {
        "type": "object",
        "properties": {
            "type": {"type": "string"},
            "text": {"type": "string"},
            "level": {"type": "integer"},
            "items": {"type": "array", "items": {"type": "string"}},
            "rows": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
        },
        "required": ["type"],
    },
}

_INLINE = re.compile(r"(\*\*[^*]+\*\*|\*[^*]+\*)")


def _runs(text: str):
    """'Du **gras** et *italique*' -> [(texte, gras, italique)]."""
    out = []
    for part in _INLINE.split(text or ""):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**"):
            out.append((part[2:-2], True, False))
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            out.append((part[1:-1], False, True))
        else:
            out.append((part, False, False))
    return out


def _out_path(ctx: ToolContext, path: str, ext: str, overwrite: bool) -> Path:
    if not Path(path).suffix:
        path = path + ext
    if Path(path).suffix.lower() != ext:
        raise ToolError(f"L'extension doit être {ext}")
    p = ctx.writable(path)
    if p.exists():
        if not overwrite:
            stem, n = p.stem, 2
            while p.exists():
                p = p.with_name(f"{stem} ({n}){ext}")
                n += 1
        elif not ctx.ask(WRITE, f"Écraser le fichier existant {p} ?"):
            raise ToolError("Écrasement refuse par l'utilisateur.")
    return p


def _check_blocks(blocks) -> list[dict]:
    if not isinstance(blocks, list) or not blocks:
        raise ToolError("blocks doit être une liste non vide.")
    return [b for b in blocks if isinstance(b, dict) and b.get("type")]


# ---------------------------------------------------------------------- Word
class CreateWord(Tool):
    name = "create_word"
    category = WRITE
    description = "Crée un document Word (.docx) mis en forme a partir de blocs (titres, paragraphes, listes, tableaux, code)."
    parameters = obj({
        "path": {"type": "string", "description": "Chemin du .docx (relatif = dossier de sortie de Noor)"},
        "title": {"type": "string"},
        "blocks": BLOCKS_SCHEMA,
        "overwrite": {"type": "boolean"},
    }, ["path", "title", "blocks"])

    def summary(self, a):
        return f"Création du document Word {Path(a.get('path', '')).name}"

    def run(self, ctx: ToolContext, path: str, title: str, blocks: list, overwrite: bool = False) -> str:
        import docx  # noqa: PLC0415
        from docx.shared import Pt, RGBColor  # noqa: PLC0415

        p = _out_path(ctx, path, ".docx", overwrite)
        d = docx.Document()
        st = d.styles["Normal"]
        st.font.name = "Calibri"
        st.font.size = Pt(11)
        d.add_heading(title, 0)

        def para(text, style=None):
            par = d.add_paragraph(style=style)
            for t, b, i in _runs(text):
                r = par.add_run(t)
                r.bold, r.italic = b, i
            return par

        for b in _check_blocks(blocks):
            ctx.check_cancel()
            t = b["type"]
            if t == "heading":
                d.add_heading(b.get("text", ""), max(1, min(3, int(b.get("level") or 1))))
            elif t == "paragraph":
                para(b.get("text", ""))
            elif t in ("bullets", "numbered"):
                for it in b.get("items") or []:
                    para(it, "List Bullet" if t == "bullets" else "List Number")
            elif t == "table":
                rows = b.get("rows") or []
                if rows:
                    ncols = max(len(r) for r in rows)
                    tab = d.add_table(rows=len(rows), cols=ncols)
                    tab.style = "Light Grid Accent 1"
                    for i, row in enumerate(rows):
                        for j in range(ncols):
                            cell = tab.cell(i, j)
                            cell.text = str(row[j]) if j < len(row) else ""
                            if i == 0:
                                for r in cell.paragraphs[0].runs:
                                    r.bold = True
                    d.add_paragraph()
            elif t == "code":
                par = d.add_paragraph()
                r = par.add_run(b.get("text", ""))
                r.font.name = "Consolas"
                r.font.size = Pt(9.5)
                r.font.color.rgb = RGBColor(0x1F, 0x3A, 0x5F)
            elif t == "page_break":
                d.add_page_break()
        d.save(str(p))
        ctx.produced_file(p)
        return f"Document Word créé : {p}"


# --------------------------------------------------------------------- Excel
class CreateExcel(Tool):
    name = "create_excel"
    category = WRITE
    description = ("Crée un classeur Excel (.xlsx). Chaque feuille : name, rows (1re ligne = en-tetes). "
                   "Les nombres sont convertis automatiquement ; une cellule commencant par '=' est une formule Excel "
                   "(ex. =SUM(B2:B10)).")
    parameters = obj({
        "path": {"type": "string"},
        "sheets": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"},
            "rows": {"type": "array", "items": {"type": "array", "items": {}}},
        }, "required": ["name", "rows"]}},
        "overwrite": {"type": "boolean"},
    }, ["path", "sheets"])

    def summary(self, a):
        return f"Création du tableau Excel {Path(a.get('path', '')).name}"

    @staticmethod
    def _value(v):
        if isinstance(v, (int, float)) or v is None:
            return v
        s = str(v).strip()
        if s.startswith("="):
            return s
        num = s.replace(" ", "").replace(" ", "").replace(",", ".")
        if re.fullmatch(r"-?\d+(\.\d+)?", num):
            return float(num) if "." in num else int(num)
        return s

    def run(self, ctx: ToolContext, path: str, sheets: list, overwrite: bool = False) -> str:
        import openpyxl  # noqa: PLC0415
        from openpyxl.styles import Alignment, Font, PatternFill  # noqa: PLC0415
        from openpyxl.utils import get_column_letter  # noqa: PLC0415

        if not sheets:
            raise ToolError("Au moins une feuille est nécessaire.")
        p = _out_path(ctx, path, ".xlsx", overwrite)
        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        head_fill = PatternFill("solid", fgColor="1F4E79")
        for sh in sheets:
            ws = wb.create_sheet(str(sh.get("name") or "Feuille")[:31])
            rows = sh.get("rows") or []
            for row in rows:
                ws.append([self._value(v) for v in row])
            if rows:
                for c in ws[1]:
                    c.font = Font(bold=True, color="FFFFFF")
                    c.fill = head_fill
                    c.alignment = Alignment(horizontal="center", vertical="center")
                ws.freeze_panes = "A2"
                ws.auto_filter.ref = ws.dimensions
                for j in range(1, ws.max_column + 1):
                    width = max(len(str(ws.cell(i, j).value or "")) for i in range(1, min(ws.max_row, 200) + 1))
                    ws.column_dimensions[get_column_letter(j)].width = max(10, min(60, width + 2))
        wb.save(str(p))
        ctx.produced_file(p)
        return f"Classeur Excel créé : {p} ({len(sheets)} feuille(s))"


# ---------------------------------------------------------------- PowerPoint
class CreatePowerPoint(Tool):
    name = "create_powerpoint"
    category = WRITE
    description = ("Crée une présentation PowerPoint (.pptx) 16:9 sobre et lisible. Diapositives : title, bullets "
                   "(5 points courts max conseille), notes (notes de l'orateur, optionnel).")
    parameters = obj({
        "path": {"type": "string"},
        "title": {"type": "string"},
        "subtitle": {"type": "string"},
        "slides": {"type": "array", "items": {"type": "object", "properties": {
            "title": {"type": "string"},
            "bullets": {"type": "array", "items": {"type": "string"}},
            "notes": {"type": "string"},
        }, "required": ["title"]}},
        "overwrite": {"type": "boolean"},
    }, ["path", "title", "slides"])

    def summary(self, a):
        return f"Création de la présentation {Path(a.get('path', '')).name}"

    def run(self, ctx: ToolContext, path: str, title: str, slides: list, subtitle: str = "",
            overwrite: bool = False) -> str:
        from pptx import Presentation  # noqa: PLC0415
        from pptx.dml.color import RGBColor  # noqa: PLC0415
        from pptx.util import Emu, Pt  # noqa: PLC0415

        p = _out_path(ctx, path, ".pptx", overwrite)
        prs = Presentation()
        prs.slide_width, prs.slide_height = Emu(12192000), Emu(6858000)
        dark, accent, light = RGBColor(0x11, 0x18, 0x27), RGBColor(0x0A, 0x84, 0xFF), RGBColor(0xF5, 0xF5, 0xF7)

        W, H, M = prs.slide_width, prs.slide_height, Emu(560000)

        def place(shape, left, top, width, height):
            shape.left, shape.top, shape.width, shape.height = Emu(left), Emu(top), Emu(width), Emu(height)

        def bg(slide, color):
            fill = slide.background.fill
            fill.solid()
            fill.fore_color.rgb = color

        s = prs.slides.add_slide(prs.slide_layouts[0])
        bg(s, dark)
        place(s.shapes.title, M, int(H * 0.30), W - 2 * M, int(H * 0.25))
        place(s.placeholders[1], M, int(H * 0.57), W - 2 * M, int(H * 0.15))
        s.shapes.title.text = title
        s.shapes.title.text_frame.paragraphs[0].runs[0].font.color.rgb = light
        s.shapes.title.text_frame.paragraphs[0].runs[0].font.size = Pt(44)
        s.shapes.title.text_frame.paragraphs[0].runs[0].font.bold = True
        sub = s.placeholders[1]
        sub.text = subtitle or ""
        if sub.text_frame.paragraphs[0].runs:
            sub.text_frame.paragraphs[0].runs[0].font.color.rgb = accent

        for sd in slides:
            ctx.check_cancel()
            s = prs.slides.add_slide(prs.slide_layouts[1])
            place(s.shapes.title, M, Emu(380000), W - 2 * M, Emu(1000000))
            place(s.placeholders[1], M, Emu(1550000), W - 2 * M, H - Emu(1550000) - M)
            s.shapes.title.text = sd.get("title", "")
            s.shapes.title.text_frame.paragraphs[0].alignment = 1  # gauche
            tr = s.shapes.title.text_frame.paragraphs[0].runs
            if tr:
                tr[0].font.size = Pt(32)
                tr[0].font.bold = True
                tr[0].font.color.rgb = dark
            body = s.placeholders[1].text_frame
            body.clear()
            for i, item in enumerate(sd.get("bullets") or []):
                para = body.paragraphs[0] if i == 0 else body.add_paragraph()
                para.text = item
                for r in para.runs:
                    r.font.size = Pt(22)
            bar = s.shapes.add_shape(1, Emu(0), Emu(0), Emu(12192000), Emu(120000))
            bar.fill.solid()
            bar.fill.fore_color.rgb = accent
            bar.line.fill.background()
            if sd.get("notes"):
                s.notes_slide.notes_text_frame.text = sd["notes"]
        prs.save(str(p))
        ctx.produced_file(p)
        return f"Présentation créée : {p} ({len(slides) + 1} diapositives)"


# ----------------------------------------------------------------------- PDF
_FONT_SETS = [
    ("C:/Windows/Fonts/", "arial.ttf", "arialbd.ttf", "ariali.ttf", "arialbi.ttf", "consola.ttf"),
    ("C:/Windows/Fonts/", "segoeui.ttf", "segoeuib.ttf", "segoeuii.ttf", "segoeuiz.ttf", "cour.ttf"),
    ("/usr/share/fonts/truetype/dejavu/", "DejaVuSans.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans-Oblique.ttf",
     "DejaVuSans-BoldOblique.ttf", "DejaVuSansMono.ttf"),
]
_fonts_cache: tuple[str, str, str] | None = None


def _pdf_fonts() -> tuple[str, str, str]:
    """Police TrueType complete (accents, exposants, symboles) : Arial sous Windows. Repli : Helvetica."""
    global _fonts_cache
    if _fonts_cache:
        return _fonts_cache
    from reportlab.lib.fonts import addMapping  # noqa: PLC0415
    from reportlab.pdfbase import pdfmetrics  # noqa: PLC0415
    from reportlab.pdfbase.ttfonts import TTFont  # noqa: PLC0415

    for folder, reg, bold, ital, boldital, mono in _FONT_SETS:
        files = [Path(folder) / f for f in (reg, bold, ital, boldital, mono)]
        if all(f.exists() for f in files):
            names = ["NoorSans", "NoorSans-Bold", "NoorSans-Italic", "NoorSans-BoldItalic", "NoorMono"]
            for n, f in zip(names, files):
                pdfmetrics.registerFont(TTFont(n, str(f)))
            addMapping("NoorSans", 0, 0, "NoorSans")
            addMapping("NoorSans", 1, 0, "NoorSans-Bold")
            addMapping("NoorSans", 0, 1, "NoorSans-Italic")
            addMapping("NoorSans", 1, 1, "NoorSans-BoldItalic")
            _fonts_cache = ("NoorSans", "NoorSans-Bold", "NoorMono")
            return _fonts_cache
    _fonts_cache = ("Helvetica", "Helvetica-Bold", "Courier")
    return _fonts_cache


class CreatePdf(Tool):
    name = "create_pdf"
    category = WRITE
    description = "Crée un PDF propre (A4) a partir de blocs : titres, paragraphes, listes, tableaux, code."
    parameters = obj({
        "path": {"type": "string"},
        "title": {"type": "string"},
        "blocks": BLOCKS_SCHEMA,
        "overwrite": {"type": "boolean"},
    }, ["path", "title", "blocks"])

    def summary(self, a):
        return f"Création du PDF {Path(a.get('path', '')).name}"

    def run(self, ctx: ToolContext, path: str, title: str, blocks: list, overwrite: bool = False) -> str:
        from xml.sax.saxutils import escape  # noqa: PLC0415

        from reportlab.lib import colors  # noqa: PLC0415
        from reportlab.lib.pagesizes import A4  # noqa: PLC0415
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet  # noqa: PLC0415
        from reportlab.lib.units import cm  # noqa: PLC0415
        from reportlab.platypus import (ListFlowable, ListItem, PageBreak, Paragraph, Preformatted,  # noqa: PLC0415
                                        SimpleDocTemplate, Spacer, Table, TableStyle)

        p = _out_path(ctx, path, ".pdf", overwrite)
        regular, bold, mono = _pdf_fonts()
        ss = getSampleStyleSheet()
        for name in ("Title", "Heading1", "Heading2", "Heading3"):
            ss[name].fontName = bold
        ss["Heading1"].textColor = colors.HexColor("#1F4E79")
        body = ParagraphStyle("body", parent=ss["BodyText"], fontName=regular, fontSize=10.5, leading=15)
        code = ParagraphStyle("code", parent=ss["Code"], fontName=mono, fontSize=8.5, leading=11,
                              backColor=colors.HexColor("#F2F4F7"), borderPadding=6, leftIndent=6)
        cell = ParagraphStyle("cell", parent=body, fontSize=9, leading=12)
        head = ParagraphStyle("head", parent=cell, fontName=bold, textColor=colors.white)

        def rich(text: str) -> str:
            out = []
            for t, b, i in _runs(text):
                t = escape(t)
                out.append(f"<b>{t}</b>" if b else (f"<i>{t}</i>" if i else t))
            return "".join(out)

        story = [Paragraph(escape(title), ss["Title"]), Spacer(1, 0.3 * cm)]
        for b in _check_blocks(blocks):
            ctx.check_cancel()
            t = b["type"]
            if t == "heading":
                lvl = max(1, min(3, int(b.get("level") or 1)))
                story.append(Paragraph(escape(b.get("text", "")), ss[f"Heading{lvl}"]))
            elif t == "paragraph":
                story.append(Paragraph(rich(b.get("text", "")), body))
            elif t in ("bullets", "numbered"):
                items = [ListItem(Paragraph(rich(x), body)) for x in (b.get("items") or [])]
                story.append(ListFlowable(items, bulletType="bullet" if t == "bullets" else "1", leftIndent=14))
            elif t == "table":
                rows = b.get("rows") or []
                if rows:
                    ncols = max(len(r) for r in rows)
                    data = [[Paragraph(rich(str(r[j])) if j < len(r) else "", head if i == 0 else cell)
                             for j in range(ncols)] for i, r in enumerate(rows)]
                    tab = Table(data, repeatRows=1, colWidths=[(A4[0] - 4 * cm) / ncols] * ncols)
                    tab.setStyle(TableStyle([
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F4E79")),
                        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                        ("FONTNAME", (0, 0), (-1, 0), bold),
                        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#C9CED6")),
                        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F5F7FA")]),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ]))
                    story.append(tab)
            elif t == "code":
                story.append(Preformatted(b.get("text", ""), code))
            elif t == "page_break":
                story.append(PageBreak())
            story.append(Spacer(1, 0.18 * cm))

        def footer(canvas, doc):
            canvas.saveState()
            canvas.setFont(regular, 8)
            canvas.setFillColor(colors.HexColor("#8E8E93"))
            canvas.drawRightString(A4[0] - 2 * cm, 1.2 * cm, f"{title[:60]} - page {doc.page}")
            canvas.restoreState()

        SimpleDocTemplate(str(p), pagesize=A4, leftMargin=2 * cm, rightMargin=2 * cm, topMargin=2 * cm,
                          bottomMargin=2 * cm, title=title, author="Noor").build(story, onFirstPage=footer,
                                                                                  onLaterPages=footer)
        ctx.produced_file(p)
        return f"PDF créé : {p}"


TOOLS = [CreateWord(), CreateExcel(), CreatePowerPoint(), CreatePdf()]
