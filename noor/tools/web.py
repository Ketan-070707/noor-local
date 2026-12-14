"""Outils Internet : lire une page, télécharger un fichier, recherche de secours sans clé.

La recherche principale passe par l'outil web_search intégré au fournisseur (voir core/agent.py).
"""
from __future__ import annotations

import html
import re
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, unquote, urljoin, urlparse

from noor.tools.base import INTERNET, Tool, ToolContext, ToolError, clip, obj, untrusted

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36 NoorAssistant/4")
MAX_DOWNLOAD = 200 * 1024 * 1024


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form", "iframe"}
    BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "tr", "section", "article", "pre", "table"}

    def __init__(self, base: str):
        super().__init__(convert_charrefs=True)
        self.base = base
        self.parts: list[str] = []
        self.links: list[tuple[str, str]] = []
        self.title = ""
        self._skip = 0
        self._in_title = False
        self._href = None
        self._link_text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "a":
            href = dict(attrs).get("href")
            if href and not href.startswith(("javascript:", "#", "mailto:")):
                self._href = urljoin(self.base, href)
                self._link_text = []
        if tag in self.BLOCK:
            self.parts.append("\n")
        if tag in ("h1", "h2", "h3"):
            self.parts.append("## ")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag == "a" and self._href:
            text = " ".join("".join(self._link_text).split())
            if text and len(self.links) < 60:
                self.links.append((text[:80], self._href))
            self._href = None
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._skip:
            return
        self.parts.append(data)
        if self._href is not None:
            self._link_text.append(data)

    def text(self) -> str:
        raw = "".join(self.parts)
        raw = re.sub(r"[ \t\r\f\v]+", " ", raw)
        raw = re.sub(r"\n\s*\n+", "\n\n", raw)
        return raw.strip()


def _client():
    try:
        import httpx  # noqa: PLC0415
    except Exception as exc:  # pragma: no cover
        raise ToolError("Module httpx absent : relance l'installateur.") from exc
    return httpx.Client(headers={"User-Agent": UA, "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.7"},
                        follow_redirects=True, timeout=25.0)


def _check_url(url: str) -> str:
    u = urlparse(url.strip())
    if u.scheme not in ("http", "https") or not u.netloc:
        raise ToolError("Seules les adresses http(s) sont acceptees.")
    return url.strip()


def _filename_from(resp, url: str) -> str:
    cd = resp.headers.get("content-disposition", "")
    m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", cd, re.I)
    name = unquote(m.group(1)) if m else unquote(Path(urlparse(url).path).name)
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "téléchargement"
    if "." not in name:
        ctype = resp.headers.get("content-type", "")
        ext = {"application/pdf": ".pdf", "text/html": ".html", "image/png": ".png", "image/jpeg": ".jpg",
               "application/zip": ".zip"}.get(ctype.split(";")[0].strip(), "")
        name += ext
    return name[:150]


class WebFetch(Tool):
    name = "web_fetch"
    category = INTERNET
    description = ("Lit une page Web (texte principal + liens) OU telecharge un fichier si save_to est donne "
                   "(dossier ou chemin complet). Utilise-le pour lire une page trouvee par la recherche ou "
                   "télécharger un PDF.")
    parameters = obj({
        "url": {"type": "string"},
        "save_to": {"type": "string", "description": "Optionnel : dossier ou fichier de destination du téléchargement"},
        "max_chars": {"type": "integer", "description": "Défaut 15000"},
    }, ["url"])

    def summary(self, a):
        host = urlparse(a.get("url", "")).netloc
        return f"Téléchargement depuis {host}" if a.get("save_to") else f"Lecture de la page {host}"

    def run(self, ctx: ToolContext, url: str, save_to: str = "", max_chars: int = 15_000) -> str:
        url = _check_url(url)
        with _client() as c:
            if save_to:
                with c.stream("GET", url) as r:
                    r.raise_for_status()
                    dest = ctx.writable(save_to)
                    if dest.is_dir() or not Path(save_to).suffix:
                        dest.mkdir(parents=True, exist_ok=True)
                        dest = dest / _filename_from(r, str(r.url))
                    stem, ext, n = dest.stem, dest.suffix, 2
                    while dest.exists():
                        dest = dest.with_name(f"{stem} ({n}){ext}")
                        n += 1
                    size = 0
                    with open(dest, "wb") as f:
                        for chunk in r.iter_bytes(65536):
                            ctx.check_cancel()
                            size += len(chunk)
                            if size > MAX_DOWNLOAD:
                                raise ToolError("Fichier trop volumineux (> 200 Mo).")
                            f.write(chunk)
                ctx.produced_file(dest)
                return f"Telecharge : {dest} ({size / 1024:.0f} Ko)"
            r = c.get(url)
            r.raise_for_status()
            ctype = r.headers.get("content-type", "")
            if "pdf" in ctype:
                return ("C'est un PDF : telecharge-le avec save_to (ex. le dossier de sortie) "
                        "puis lis-le avec read_file.")
            if "html" not in ctype and "text" not in ctype and "json" not in ctype:
                return f"Contenu non textuel ({ctype}). Utilise save_to pour le télécharger."
            if "html" in ctype:
                parser = _TextExtractor(str(r.url))
                parser.feed(r.text)
                body = parser.text()
                links = "\n".join(f"- {t} -> {h}" for t, h in parser.links[:40])
                out = f"Titre : {html.unescape(parser.title.strip())}\nURL : {r.url}\n\n{clip(body, max_chars)}"
                if links:
                    out += f"\n\nLiens de la page :\n{links}"
            else:
                out = clip(r.text, max_chars)
            return untrusted(out, f"page {urlparse(str(r.url)).netloc}")


class WebSearchLite(Tool):
    name = "web_search_lite"
    category = INTERNET
    description = ("Recherche Internet de secours (DuckDuckGo, sans clé). A utiliser seulement si la recherche "
                   "intégrée n'est pas disponible. Renvoie titres, liens et extraits.")
    parameters = obj({"query": {"type": "string"}}, ["query"])

    def summary(self, a):
        return f"Recherche : {a.get('query', '')}"

    def run(self, ctx: ToolContext, query: str) -> str:
        with _client() as c:
            r = c.post("https://html.duckduckgo.com/html/", data={"q": query, "kl": "fr-fr"})
            r.raise_for_status()
        results = []
        for m in re.finditer(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>(.*?)'
                             r'(?:<a[^>]+class="result__snippet"[^>]*>(.*?)</a>)?', r.text, re.S):
            href = html.unescape(m.group(1))
            if "uddg=" in href:
                href = unquote(parse_qs(urlparse(href).query).get("uddg", [href])[0])
            title = re.sub("<[^>]+>", "", html.unescape(m.group(2))).strip()
            snippet = re.sub("<[^>]+>", "", html.unescape(m.group(4) or "")).strip()
            results.append(f"- {title}\n  {href}\n  {snippet}")
            if len(results) >= 8:
                break
        time.sleep(0.2)
        if not results:
            return "Aucun résultat (ou recherche bloquee). Essaie une autre formulation."
        return untrusted("\n".join(results), "résultats de recherche")


TOOLS = [WebFetch(), WebSearchLite()]
