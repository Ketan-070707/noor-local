"""Outils fichiers : lister, chercher, lire (txt, PDF, Word, Excel, PowerPoint), écrire, ranger, corbeille."""
from __future__ import annotations

import ctypes
import fnmatch
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

from noor.tools.base import READ, WRITE, Tool, ToolContext, ToolError, clip, obj, untrusted

TEXT_EXT = {".txt", ".md", ".py", ".csv", ".json", ".log", ".html", ".htm", ".xml", ".ini", ".cfg", ".yaml",
            ".yml", ".tex", ".bat", ".ps1", ".js", ".ts", ".c", ".cpp", ".h", ".java", ".m", ".sql", ".lua"}
SKIP_DIRS = {"node_modules", ".git", "__pycache__", ".venv", "venv", "AppData", "$RECYCLE.BIN", ".cache"}


def _human_size(n: int) -> str:
    for unit in ("o", "Ko", "Mo", "Go"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.1f} To"


class ListFolder(Tool):
    name = "list_folder"
    category = READ
    description = ("Liste le contenu d'un dossier (nom, type, taille, date). "
                   "Utilise des chemins absolus Windows ; ~ = dossier utilisateur.")
    parameters = obj({
        "path": {"type": "string", "description": "Dossier a lister"},
        "pattern": {"type": "string", "description": "Filtre optionnel, ex. *.pdf"},
    }, ["path"])

    def summary(self, a):
        return f"Lecture du dossier {a.get('path', '')}"

    def run(self, ctx: ToolContext, path: str, pattern: str = "") -> str:
        p = ctx.readable(path)
        if not p.is_dir():
            raise ToolError(f"Ce n'est pas un dossier : {p}")
        rows = []
        for e in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
            if pattern and not fnmatch.fnmatch(e.name.lower(), pattern.lower()):
                continue
            try:
                st = e.stat()
            except OSError:
                continue
            kind = "dossier" if e.is_dir() else _human_size(st.st_size)
            rows.append(f"{e.name}  |  {kind}  |  {datetime.fromtimestamp(st.st_mtime):%Y-%m-%d %H:%M}")
            if len(rows) >= 400:
                rows.append("... (liste tronquée a 400 éléments)")
                break
        return f"Dossier {p} ({len(rows)} éléments)\n" + "\n".join(rows)


class FindFiles(Tool):
    name = "find_files"
    category = READ
    description = ("Cherche des fichiers par nom (mots ou motif *.ext) dans les dossiers de l'utilisateur "
                   "(Documents, Téléchargements, Bureau, OneDrive...) ou dans un dossier donne.")
    parameters = obj({
        "query": {"type": "string", "description": "Mots du nom ou motif, ex. 'ma211 td4' ou '*.CATPart'"},
        "root": {"type": "string", "description": "Dossier de depart optionnel"},
        "max_results": {"type": "integer", "description": "Défaut 40"},
    }, ["query"])

    def summary(self, a):
        return f"Recherche de fichiers : {a.get('query', '')}"

    def run(self, ctx: ToolContext, query: str, root: str = "", max_results: int = 40) -> str:
        roots = [ctx.readable(root)] if root else [r for r in ctx.allowed_roots if r.exists()]
        q = query.lower().strip()
        is_glob = any(c in q for c in "*?")
        words = q.split()
        hits: list[tuple[float, Path]] = []
        deadline = time.monotonic() + 12
        for r in roots:
            for dirpath, dirnames, filenames in os.walk(r):
                ctx.check_cancel()
                dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
                for f in filenames + dirnames:
                    lf = f.lower()
                    ok = fnmatch.fnmatch(lf, q) if is_glob else all(w in lf for w in words)
                    if ok:
                        fp = Path(dirpath) / f
                        try:
                            hits.append((fp.stat().st_mtime, fp))
                        except OSError:
                            pass
                if time.monotonic() > deadline:
                    break
        hits.sort(reverse=True)
        uniq = list(dict.fromkeys(p for _, p in hits))[: max(1, min(200, max_results))]
        if not uniq:
            return f"Aucun fichier trouve pour '{query}' dans : " + ", ".join(str(r) for r in roots)
        return "\n".join(f"{p}  ({datetime.fromtimestamp(p.stat().st_mtime):%Y-%m-%d})" for p in uniq)


def extract_text(p: Path, max_chars: int = 30_000) -> str:
    ext = p.suffix.lower()
    if ext == ".pdf":
        from pypdf import PdfReader  # noqa: PLC0415
        reader = PdfReader(str(p))
        parts = []
        for i, page in enumerate(reader.pages):
            parts.append(f"--- page {i + 1} ---\n{page.extract_text() or ''}")
            if sum(len(x) for x in parts) > max_chars:
                break
        text = "\n".join(parts)
        if len(text.strip()) < 30:
            text += "\n[PDF sans texte extractible : probablement scanne (OCR prevu dans une phase suivante).]"
        return text
    if ext == ".docx":
        import docx  # noqa: PLC0415
        d = docx.Document(str(p))
        out = [para.text for para in d.paragraphs]
        for t in d.tables:
            for row in t.rows:
                out.append(" | ".join(c.text for c in row.cells))
        return "\n".join(out)
    if ext in (".xlsx", ".xlsm"):
        import openpyxl  # noqa: PLC0415
        wb = openpyxl.load_workbook(str(p), read_only=True, data_only=True)
        out = []
        for ws in wb.worksheets:
            out.append(f"--- feuille {ws.title} ---")
            for i, row in enumerate(ws.iter_rows(values_only=True)):
                out.append(" | ".join("" if v is None else str(v) for v in row))
                if i > 500:
                    out.append("... (feuille tronquée)")
                    break
        return "\n".join(out)
    if ext == ".pptx":
        from pptx import Presentation  # noqa: PLC0415
        prs = Presentation(str(p))
        out = []
        for i, slide in enumerate(prs.slides):
            out.append(f"--- diapositive {i + 1} ---")
            for shape in slide.shapes:
                if shape.has_text_frame:
                    out.append(shape.text_frame.text)
        return "\n".join(out)
    if ext in TEXT_EXT or p.stat().st_size < 2_000_000:
        raw = p.read_bytes()
        if b"\x00" in raw[:4000]:
            raise ToolError(f"Fichier binaire non lisible comme texte : {p.name}")
        for enc in ("utf-8", "cp1252", "latin-1"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
    raise ToolError(f"Format non pris en charge pour la lecture : {ext}")


class ReadFile(Tool):
    name = "read_file"
    category = READ
    description = "Lit le contenu d'un fichier : texte, code, CSV, PDF, Word (.docx), Excel (.xlsx), PowerPoint (.pptx)."
    parameters = obj({
        "path": {"type": "string"},
        "max_chars": {"type": "integer", "description": "Défaut 20000"},
    }, ["path"])

    def summary(self, a):
        return f"Lecture de {Path(a.get('path', '')).name}"

    def run(self, ctx: ToolContext, path: str, max_chars: int = 20_000) -> str:
        p = ctx.readable(path)
        if p.is_dir():
            raise ToolError("C'est un dossier : utilise list_folder.")
        text = extract_text(p, max_chars)
        return untrusted(clip(text, max(1000, min(60_000, max_chars))), f"fichier {p.name}")


class WriteTextFile(Tool):
    name = "write_text_file"
    category = WRITE
    description = ("Écrit un fichier texte (txt, md, csv, py, html...). Chemin relatif = dossier de sortie de Noor. "
                   "Refuse d'écraser un fichier existant sauf si overwrite=true.")
    parameters = obj({
        "path": {"type": "string"},
        "content": {"type": "string"},
        "overwrite": {"type": "boolean"},
    }, ["path", "content"])

    def summary(self, a):
        return f"Écriture de {Path(a.get('path', '')).name}"

    def run(self, ctx: ToolContext, path: str, content: str, overwrite: bool = False) -> str:
        p = ctx.writable(path, must_not_exist=not overwrite)
        if p.exists() and overwrite and not ctx.ask(WRITE, f"Écraser le fichier existant {p} ?"):
            raise ToolError("Écrasement refuse par l'utilisateur.")
        p.write_text(content, encoding="utf-8")
        ctx.produced_file(p)
        return f"Fichier écrit : {p} ({_human_size(p.stat().st_size)})"


class MovePath(Tool):
    name = "move_path"
    category = WRITE
    description = ("Deplace ou renomme un fichier ou un dossier (dans les dossiers autorisés). "
                   "Si destination est un dossier existant, l'élément y est place. N'ecrase jamais.")
    parameters = obj({"source": {"type": "string"}, "destination": {"type": "string"}}, ["source", "destination"])

    def summary(self, a):
        return f"Déplacement de {Path(a.get('source', '')).name}"

    def run(self, ctx: ToolContext, source: str, destination: str) -> str:
        src = ctx.resolve(source)
        if not src.exists():
            raise ToolError(f"Introuvable : {src}")
        if not ctx.is_allowed(src):
            raise ToolError(f"Source hors des dossiers autorisés : {src}")
        dst = ctx.writable(destination)
        if dst.is_dir():
            dst = dst / src.name
        if dst.exists():
            raise ToolError(f"La destination existe déjà : {dst}")
        shutil.move(str(src), str(dst))
        return f"Deplace : {src} -> {dst}"


class MakeFolder(Tool):
    name = "make_folder"
    category = WRITE
    description = "Crée un dossier (et ses parents) dans les dossiers autorisés."
    parameters = obj({"path": {"type": "string"}}, ["path"])

    def summary(self, a):
        return f"Création du dossier {Path(a.get('path', '')).name}"

    def run(self, ctx: ToolContext, path: str) -> str:
        p = ctx.writable(path)
        p.mkdir(parents=True, exist_ok=True)
        return f"Dossier pret : {p}"


def _to_recycle_bin(p: Path) -> None:
    if sys.platform != "win32":
        raise ToolError("Corbeille disponible uniquement sous Windows.")
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 0x4, 0x10, 0x40, 0x400
    op = SHFILEOPSTRUCTW(None, FO_DELETE, str(p) + "\0", None,
                         FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI, False, None, None)
    res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if res != 0 or op.fAnyOperationsAborted:
        raise ToolError(f"Mise a la corbeille impossible (code {res}).")


class DeleteToTrash(Tool):
    name = "delete_to_trash"
    category = WRITE
    description = ("Met un fichier ou dossier a la CORBEILLE (recuperable). Demande toujours une confirmation "
                   "a l'utilisateur. Il n'existe pas de suppression definitive.")
    parameters = obj({"path": {"type": "string"}}, ["path"])

    def summary(self, a):
        return f"Mise a la corbeille de {Path(a.get('path', '')).name}"

    def run(self, ctx: ToolContext, path: str) -> str:
        p = ctx.resolve(path)
        if not p.exists():
            raise ToolError(f"Introuvable : {p}")
        if not ctx.is_allowed(p):
            raise ToolError(f"Hors des dossiers autorisés : {p}")
        if not ctx.ask(WRITE, f"Mettre a la corbeille : {p}"):
            raise ToolError("Refuse par l'utilisateur.")
        _to_recycle_bin(p)
        return f"Mis a la corbeille : {p}"


TOOLS = [ListFolder(), FindFiles(), ReadFile(), WriteTextFile(), MovePath(), MakeFolder(), DeleteToTrash()]
