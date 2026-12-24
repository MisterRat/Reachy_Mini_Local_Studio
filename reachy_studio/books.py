"""Books for Reachy to read aloud: ePub, PDF and plain text, turned into chapters of short passages.

Reachy reads word for word, so what comes out of here is what is said: page
numbers, running headers, footnote marks and line breaks in the middle of words
are cleaned away, and nothing else is changed.

Books with copy protection can't be opened, and Studio doesn't remove it. A
scanned PDF holds pictures of pages, not text, and can't be read either.
"""

from __future__ import annotations

import hashlib
import io
import posixpath
import re
import statistics
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET

import httpx

MAX_FILE = 200_000_000
MAX_TEXT = 60_000_000
PASSAGE = 420  # characters: about half a minute aloud
WORDS_PER_MINUTE = 160
FORMATS = ("epub", "pdf", "txt")  # best first


class BookError(ValueError):
    """Something the user should read."""


@dataclass
class Chapter:
    """A chapter's title ("" when it has none) and paragraphs."""

    title: str = ""
    paragraphs: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- text


def _clean(text: str) -> str:
    return " ".join(text.replace("\u00ad", "").split())  # (soft hyphens are for printing)


_SENTENCE = re.compile(r"(?<=[.!?…])[\"'”’»)\]]*\s+(?=[\"'“‘«(\[]*[^\W\d_a-z])")
_ABBREVIATION = re.compile(r"(?:\b(?:Mr|Mrs|Ms|Dr|St|Prof|Sr|Jr|vs|etc|No|Vol|Capt|Col|Gen|Lt|Rev)|\b[A-Z])\.$")


def _sentences(text: str) -> list[str]:
    parts: list[str] = []
    start = 0
    for m in _SENTENCE.finditer(text):
        if not _ABBREVIATION.search(text[start:m.start()]):
            parts.append(text[start:m.end()].strip())
            start = m.end()
    parts.append(text[start:].strip())
    return [p for p in parts if p]


def passages(paragraphs: list[str]) -> list[str]:
    """Put short paragraphs together and split long ones between sentences."""
    out: list[str] = []
    now = ""
    for paragraph in paragraphs:
        pieces: list[str] = []
        for sentence in _sentences(paragraph):
            if pieces and len(pieces[-1]) + len(sentence) < PASSAGE:
                pieces[-1] += " " + sentence
            else:
                pieces.append(sentence)
        for piece in pieces:
            if now and len(now) + len(piece) >= PASSAGE:
                out.append(now)
                now = ""
            now = f"{now} {piece}".strip()
    return out + [now] if now else out


# ---------------------------------------------------------------- ePub

_BLOCKS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote", "br", "tr", "section", "article", "dd",
           "dt", "figcaption", "pre", "hr", "td", "th", "body"}
_SKIP = {"script", "style", "head", "svg", "math", "nav", "rt", "rp"}
_VOID = {"br", "hr", "img", "meta", "link", "input", "col", "wbr", "area", "base", "source"}


class _Page(HTMLParser):
    """Collects a page's paragraphs, and a new chapter at each main heading."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.chapters = [Chapter()]
        self._text: list[str] = []
        self._skip: list[str] = []
        self._note: list[str] = []  # inside a footnote mark
        self._heading: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skip or self._note:
            if tag not in _VOID:
                (self._skip or self._note).append(tag)
            return
        kind = " ".join(v or "" for k, v in attrs if k in ("epub:type", "role"))
        if tag in _SKIP:
            self._skip.append(tag)
        elif "noteref" in kind or tag == "sup":
            self._note.append(tag)
            self._mark = len(self._text)
            self._keep = "noteref" not in kind
        elif tag in _BLOCKS:
            self._end()
            if tag in ("h1", "h2", "h3"):
                self._heading = tag

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _BLOCKS and not self._skip and not self._note:
            if tag == "br" and self._heading:
                self._text.append(" ")
            else:
                self._end()

    def handle_endtag(self, tag: str) -> None:
        if self._skip or self._note:
            stack = self._skip or self._note
            if tag in stack:
                while stack.pop() != tag:
                    pass
                if not self._skip and not self._note and stack is self._note:
                    said = "".join(self._text[self._mark:])
                    # "x<sup>2</sup>" at the end of a sentence is a note; "1<sup>st</sup>" is a word.
                    if not self._keep or re.fullmatch(r"[\s\d*†‡§\[\]().,]*", said):
                        del self._text[self._mark:]
            return
        if tag in _BLOCKS:
            self._end()

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._text.append(data)

    def _end(self) -> None:
        text = _clean("".join(self._text))
        self._text = []
        heading, self._heading = self._heading, None
        if not text:
            self._heading = heading  # <h1><div>Title: the heading is still to come
            return
        now = self.chapters[-1]
        if heading in ("h1", "h2", "h3") and len(text) <= 150:
            if not now.paragraphs:  # "CHAPTER I" and then its name
                now.title = f"{now.title.rstrip('.')}. {text}" if now.title else text
                return
            if heading != "h3":
                self.chapters.append(Chapter(text))
                return
        now.paragraphs.append(text)

    def close(self) -> None:
        super().close()
        self._end()


def _xml(data: bytes) -> ET.Element:
    if b"<!ENTITY" in data[:20_000]:
        raise BookError("This ePub is damaged or unusual, and can't be opened.")
    root = ET.fromstring(data)
    for e in root.iter():
        e.tag = str(e.tag).rsplit("}", 1)[-1]
    return root


_FONTS_ONLY = ("http://www.idpf.org/2008/embedding", "http://ns.adobe.com/pdf/enc#RC")


def _read_epub(data: bytes) -> tuple[dict[str, str], list[Chapter]]:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        names = set(z.namelist())
        if sum(i.file_size for i in z.infolist() if not re.search(r"\.(jpe?g|png|gif|mp3|mp4|ttf|otf)$",
                                                                 i.filename, re.I)) > MAX_TEXT:
            raise BookError("This ePub is too large.")
        if "META-INF/encryption.xml" in names:
            methods = [e.get("Algorithm", "") for e in _xml(z.read("META-INF/encryption.xml")).iter("EncryptionMethod")]
            if any(m not in _FONTS_ONLY for m in methods):
                raise BookError("This book is copy-protected (DRM), so it can't be opened.")
        opf = next(e.get("full-path", "") for e in _xml(z.read("META-INF/container.xml")).iter("rootfile"))
        package = _xml(z.read(opf))
        about = {"title": "", "creator": "", "language": ""}
        for e in package.iter():
            if e.tag in about and not about[e.tag] and e.text:
                about[e.tag] = _clean(e.text)
        series = next((e.get("content", "") for e in package.iter("meta") if e.get("name") == "calibre:series"), "")
        items = {e.get("id"): e for e in package.iter("item")}
        chapters: list[Chapter] = []
        for ref in package.iter("itemref"):
            item = items.get(ref.get("idref"))
            if item is None or "nav" in (item.get("properties") or "").split() or ref.get("linear") == "no":
                continue
            path = posixpath.normpath(posixpath.join(posixpath.dirname(opf), unquote(item.get("href", ""))))
            if path not in names or not re.search(r"html|xml", item.get("media-type", "html")):
                continue
            page = _Page()
            page.feed(z.read(path).decode("utf-8", "replace"))
            page.close()
            for c in page.chapters:
                if not c.title and chapters and c.paragraphs:  # a chapter split over several files
                    chapters[-1].paragraphs += c.paragraphs
                elif c.title or c.paragraphs:
                    chapters.append(c)
    except (zipfile.BadZipFile, KeyError, StopIteration, ET.ParseError, RuntimeError, NotImplementedError):
        raise BookError("This ePub is damaged, and can't be opened.") from None
    found = {"title": about["title"], "author": about["creator"], "language": about["language"], "series": series}
    return found, chapters


# ---------------------------------------------------------------- PDF

_NUMBER = re.compile(r"\W*(?:page\s*)?(?:\d{1,4}|[ivxlc]{1,7})(?:\s*(?:/|of)\s*\d{1,4})?\W*", re.I)
_CHAPTER = re.compile(r"(?:chapter|part|book|prologue|epilogue|introduction|preface)\b.{0,60}", re.I)


def _same(line: str) -> str:
    return re.sub(r"\d+", "#", line)


def pdf_paragraphs(pages: list[str]) -> list[list[str]]:
    """Return each page's paragraphs, without page numbers and the lines repeated on many pages."""
    lines = [[ln.strip() for ln in page.splitlines()] for page in pages]
    tops, bottoms = Counter(), Counter()
    for page in lines:
        full = [ln for ln in page if ln]
        tops.update({_same(ln) for ln in full[:2]})
        bottoms.update({_same(ln) for ln in full[-2:]})
    enough = max(4, 0.3 * len(pages))

    widths = [len(ln) for page in lines for ln in page if len(ln) > 20]
    usual = statistics.median(widths) if widths else 60

    out: list[list[str]] = []
    for page in lines:
        kept = list(page)
        for often, end in ((tops, 0), (bottoms, -1)):  # from the edge inwards, as long as it isn't the book's text
            for _ in range(2):
                while kept and not kept[end]:
                    kept.pop(end)
                if kept and (_NUMBER.fullmatch(kept[end]) or often[_same(kept[end])] >= enough):
                    kept.pop(end)
                else:
                    break
        paragraphs = [""]
        for ln in kept:
            if not ln:
                paragraphs.append("")
                continue
            now = paragraphs[-1]
            if now.endswith("-") and ln[0].islower():
                paragraphs[-1] = now[:-1] + ln
            else:
                paragraphs[-1] = f"{now} {ln}".strip()
            if re.search(r"[.!?…:][\"'”’»)]*$", ln) and len(ln) < 0.8 * usual or _CHAPTER.fullmatch(paragraphs[-1]):
                paragraphs.append("")
        out.append([p for p in map(_clean, paragraphs) if p])
    return out


def _read_pdf(data: bytes) -> tuple[dict[str, str], list[Chapter]]:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise BookError("This PDF needs a password, so it can't be opened.")
        texts = [page.extract_text() or "" for page in reader.pages]
        about = reader.metadata
        title, author = _clean(str((about and about.title) or "")), _clean(str((about and about.author) or ""))
        starts: dict[int, str] = {}
        for entry in reader.outline:
            if not isinstance(entry, list) and (n := reader.get_destination_page_number(entry)) is not None:
                starts.setdefault(n, _clean(str(entry.title)))
    except BookError:
        raise
    except (PyPdfError, ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError, OSError):
        raise BookError("This PDF is damaged or unusual, and can't be opened.") from None
    if not texts or sum(map(len, texts)) < 40 * len(texts):
        raise BookError("This PDF has pictures of pages instead of text (a scan), so Reachy can't read it.")
    chapters = [Chapter()]
    for n, paragraphs in enumerate(pdf_paragraphs(texts)):
        if starts and n in starts:
            chapters.append(Chapter(starts[n]))
            if paragraphs and starts[n].casefold() in (paragraphs[0].casefold(), " ".join(paragraphs[:2]).casefold()):
                paragraphs = paragraphs[1 if paragraphs[0].casefold() == starts[n].casefold() else 2:]
        for i, p in enumerate(paragraphs):
            if not starts and i < 2 and _CHAPTER.fullmatch(p):
                chapters.append(Chapter(p))
                continue
            before = chapters[-1].paragraphs
            if i == 0 and before and not re.search(r"[.!?…:][\"'”’»)]*$", before[-1]):  # goes on from the last page
                before[-1] = before[-1][:-1] + p if before[-1].endswith("-") and p[0].islower() else f"{before[-1]} {p}"
            else:
                before.append(p)
    return {"title": title, "author": author, "language": "", "series": ""}, chapters


# ---------------------------------------------------------------- plain text


def _read_txt(data: bytes) -> tuple[dict[str, str], list[Chapter]]:
    for encoding in ("utf-8-sig", "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "cp1252", "latin-1"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if "\0" in text:
        raise BookError("This isn't a text file.")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n\s*\n", text)
    if len(blocks) < text.count("\n") / 40:  # one paragraph on each line
        blocks = text.split("\n")
    chapters = [Chapter()]
    for p in filter(None, map(_clean, blocks)):
        if _CHAPTER.fullmatch(p) and not p.endswith((",", ";")) and len(p) < 70:
            if chapters[-1].paragraphs or not chapters[-1].title:
                chapters.append(Chapter(p))
            continue
        chapters[-1].paragraphs.append(p)
    return {"title": "", "author": "", "language": "", "series": ""}, chapters


# ---------------------------------------------------------------- a book


def convert(name: str, data: bytes, about: dict[str, str] | None = None) -> dict[str, Any]:
    """Turn a file into the book Reachy reads; *about* (from Calibre) wins over what the file says."""
    if len(data) > MAX_FILE:
        raise BookError("This file is too large.")
    stem, _, ending = name.replace("\\", "/").rsplit("/", 1)[-1].rpartition(".")
    ending = ending.lower()
    if data[:4] == b"PK\x03\x04" and b"application/epub+zip" in data[:200] or ending == "epub":
        found, chapters = _read_epub(data)
    elif data[:5] == b"%PDF-" or ending == "pdf":
        found, chapters = _read_pdf(data)
    elif ending == "txt":
        found, chapters = _read_txt(data)
    else:
        raise BookError("Reachy can read ePub, PDF and plain text (.txt) books.")
    out = [{"title": c.title, "passages": p} for c in chapters if (p := passages(c.paragraphs))]
    if not out:
        raise BookError("There is no text in this file.")
    text = "\n".join(p for c in out for p in c["passages"])
    if found["author"].casefold() in ("unknown", "anonymous"):  # what programs fill in
        found["author"] = ""
    given = {k: v for k, v in (about or {}).items() if v}
    book = {**found, **given}
    return {
        "version": 1,
        "id": hashlib.sha256(text.encode()).hexdigest()[:16],
        "title": (book["title"] or stem or "Book")[:200],
        "author": book["author"][:200],
        "language": book["language"][:20],
        "series": book["series"][:200],
        "chapters": out,
    }


def summary(book: dict[str, Any]) -> dict[str, Any]:
    """What Studio shows before a book is added."""
    words = sum(len(p.split()) for c in book["chapters"] for p in c["passages"])
    middle = book["chapters"][len(book["chapters"]) // 2]
    return {
        **{k: book[k] for k in ("id", "title", "author", "series")},
        "minutes": max(1, round(words / WORDS_PER_MINUTE)),
        "chapters": [c["title"] for c in book["chapters"]][:200],
        "start": " ".join(book["chapters"][0]["passages"][:2])[:700],
        "middle": middle["passages"][len(middle["passages"]) // 2][:700],
    }


# ---------------------------------------------------------------- Calibre


class Calibre:
    """A Calibre library, read through its Content server. Nothing in the library is ever changed."""

    def __init__(self, url: str, user: str = "", password: str = "", client: httpx.Client | None = None) -> None:
        url = url.strip().rstrip("/")
        if urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).hostname:
            raise BookError("Calibre's address looks like http://192.168.1.20:8080")
        self.url, self._user, self._password = url, user, password
        self._http = client or httpx.Client(timeout=30, trust_env=False)
        self._auth: httpx.Auth | None = None

    def _get(self, path: str, **params: Any) -> httpx.Response:
        try:
            r = self._http.get(self.url + path, params=params or None, auth=self._auth)
            if r.status_code == 401 and self._auth is None and self._user:
                scheme = r.headers.get("www-authenticate", "").split(" ")[0].lower()
                if scheme == "digest":
                    self._auth = httpx.DigestAuth(self._user, self._password)
                elif self.url.startswith("https://"):
                    self._auth = httpx.BasicAuth(self._user, self._password)
                else:
                    raise BookError("Calibre asks for the password unprotected. In Calibre's server settings, set the "
                                    "authentication type to auto or digest.")
                r = self._http.get(self.url + path, params=params or None, auth=self._auth)
        except httpx.HTTPError:
            raise BookError("Calibre doesn't answer. Is its Content server running (Connect/share, Start Content "
                            "server), and may other computers reach it?") from None
        if r.status_code in (401, 403):
            raise BookError("Calibre wants a user name and password." if not self._user
                            else "Calibre refused the user name or password.")
        if r.status_code != 200:
            raise BookError(f"Calibre answered with an error (HTTP {r.status_code}).")
        return r

    def _json(self, path: str, **params: Any) -> dict[str, Any]:
        answer = self._get(path, **params)
        try:
            data = answer.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise BookError("There is no Calibre Content server at that address.")
        return data

    def libraries(self) -> dict[str, str]:
        """Return {id: name}, the usual one first."""
        info = self._json("/ajax/library-info")
        names = {str(k): str(v) for k, v in (info.get("library_map") or {}).items()}
        if not names:
            raise BookError("There is no Calibre Content server at that address.")
        return dict(sorted(names.items(), key=lambda kv: kv[0] != info.get("default_library")))

    def search(self, words: str, library: str, offset: int = 0, num: int = 25) -> dict[str, Any]:
        """Return {"total", "books"}: the newest books, or those that match (a Calibre search works too)."""
        order = {"sort": "title", "sort_order": "asc"} if words else {"sort": "timestamp", "sort_order": "desc"}
        got = self._json("/ajax/search", query=words, library_id=library, offset=offset, num=num, **order)
        ids = [int(i) for i in got.get("book_ids") or []]
        if not ids:
            return {"total": int(got.get("total_num") or 0), "books": []}
        found = self._json("/ajax/books", ids=",".join(map(str, ids)), library_id=library)
        books = [self._book(i, b) for i in ids if isinstance(b := found.get(str(i)), dict)]
        return {"total": int(got.get("total_num") or 0), "books": books}

    @staticmethod
    def _book(book_id: int, b: dict[str, Any]) -> dict[str, Any]:
        formats = [str(f).lower() for f in b.get("formats") or []]
        series = str(b.get("series") or "")
        if series and b.get("series_index") is not None:
            series += f", {float(b['series_index']):g}"
        return {"id": book_id, "title": str(b.get("title") or ""), "author": ", ".join(b.get("authors") or []),
                "series": series, "format": next((f for f in FORMATS if f in formats), None), "formats": formats}

    def book(self, book_id: int, library: str) -> dict[str, Any]:
        """Fetch a book in the best format there is, and convert it."""
        got = self._json("/ajax/books", ids=str(int(book_id)), library_id=library).get(str(int(book_id)))
        if not isinstance(got, dict):
            raise BookError("That book isn't in the library any more.")
        entry = self._book(int(book_id), got)
        if entry["format"] is None:
            raise BookError("Reachy can read ePub, PDF and plain text. Calibre can convert this book to ePub first.")
        data = self._get(f"/get/{entry['format']}/{int(book_id)}/{library}").content
        return convert(f"{entry['title']}.{entry['format']}", data,
                       {k: entry[k] for k in ("title", "author", "series")})
