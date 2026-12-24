# ruff: noqa: E501
"""Books: conversion, Calibre, and getting them onto the robot."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import httpx
import pytest

from reachy_studio import books, daemon_swap, robot_books

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="runs the robot's (Linux) script")


def epub(pages: dict[str, str], encryption: str = "", extra: str = "") -> bytes:
    buf = io.BytesIO()
    items = "".join(f'<item id="i{n}" href="{name}" media-type="application/xhtml+xml"/>' for n, name in enumerate(pages))
    spine = "".join(f'<itemref idref="i{n}"/>' for n in range(len(pages)))
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                   '<rootfile full-path="OEBPS/book.opf"/></rootfiles></container>')
        if encryption:
            z.writestr("META-INF/encryption.xml", f'<encryption><EncryptedData><EncryptionMethod Algorithm="{encryption}"/>'
                       "</EncryptedData></encryption>")
        z.writestr("OEBPS/book.opf", '<package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/">'
                   "<metadata><dc:title>The Sea</dc:title><dc:creator>A. Writer</dc:creator><dc:language>en</dc:language>"
                   f'{extra}</metadata><manifest>{items}</manifest><spine>{spine}</spine></package>')
        for name, body in pages.items():
            z.writestr(f"OEBPS/{name}", f"<html><head><title>x</title><style>p{{}}</style></head><body>{body}</body></html>")
    return buf.getvalue()


def said(book: dict) -> list[tuple[str, str]]:
    return [(c["title"], " ".join(c["passages"])) for c in book["chapters"]]


def test_epub_is_read_word_for_word():
    """Chapters from headings, also split over files; notes, scripts and soft hyphens left out, words kept."""
    book = books.convert("x.epub", epub({
        "a.xhtml": "<h1>I</h1><h2>The start</h2><p>It was the 1<sup>st</sup> of May.<sup>12</sup> A won\u00adder\u00adful day"
                   '<a epub:type="noteref" href="#n">*</a>.</p><script>no()</script><div><div>Mr. Hale &amp; I<br/>went out.</div></div>',
        "b.xhtml": "<p>It went on, x<sup>2</sup>.</p>",
        "c%20d.xhtml": "<h1>Two</h1><p>The end.</p>",
    }).replace(b"c%20d", b"c%20d"))
    assert book["title"] == "The Sea" and book["author"] == "A. Writer"
    assert said(book)[0] == ("I. The start", "It was the 1st of May. A wonderful day. Mr. Hale & I went out. It went on, x.")


def test_protected_and_broken_books_are_refused():
    page = {"a.xhtml": "<p>Text.</p>"}
    with pytest.raises(books.BookError, match="copy-protected"):
        books.convert("x.epub", epub(page, encryption="http://www.w3.org/2001/04/xmlenc#aes128-cbc"))
    assert books.convert("x.epub", epub(page, encryption="http://www.idpf.org/2008/embedding"))  # only its fonts
    for name, data in (("x.epub", b"PK\x03\x04nonsense"), ("x.pdf", b"%PDF-1.4 nonsense"), ("x.docx", b"PK"),
                       ("x.epub", epub({"a.xhtml": "<img src='scan.jpg'/>"})), ("x.txt", b"a\0b")):
        with pytest.raises(books.BookError):
            books.convert(name, data)


def test_pdf_lines_become_paragraphs():
    """Running headers, page numbers and broken words go; the first line of a page is only a header when it repeats."""
    pages = [f"THE SEA {n}\n\nThis is long line {word} of the book, and it is bro-\nken here, page {word} of the story that goes\n"
             f"on and on, until the end.\nAnother paragraph {word} begins here and runs on over the\n{n}" for n, word in
             enumerate(("one", "two", "three", "four", "five"), 1)]
    out = books.pdf_paragraphs(pages)
    assert out[0] == ["This is long line one of the book, and it is broken here, page one of the story that goes on and on, "
                      "until the end.", "Another paragraph one begins here and runs on over the"]
    assert not any("THE SEA" in p for page in out for p in page)


def test_a_scan_is_recognised():
    from pypdf import PdfWriter

    w = PdfWriter()
    w.add_blank_page(200, 200)
    buf = io.BytesIO()
    w.write(buf)
    with pytest.raises(books.BookError, match="scan"):
        books.convert("scan.pdf", buf.getvalue())
    w.encrypt("secret")
    buf = io.BytesIO()
    w.write(buf)
    with pytest.raises(books.BookError, match="password"):
        books.convert("locked.pdf", buf.getvalue())


def test_text_files_and_passages():
    text = "CHAPTER ONE\r\n\r\nFirst line\r\nof a paragraph.\r\n\r\n" + "A sentence of the book. " * 60 + "\r\n\r\nChapter 2\r\n\r\nBye."
    book = books.convert("My book.txt", text.encode("cp1252"))
    assert book["title"] == "My book" and [c["title"] for c in book["chapters"]] == ["CHAPTER ONE", "Chapter 2"]
    lengths = [len(p) for p in book["chapters"][0]["passages"]]
    assert max(lengths) <= books.PASSAGE and len(lengths) > 2
    assert " ".join(book["chapters"][0]["passages"]).split() == ("First line of a paragraph. " + "A sentence of the book. " * 60).split()
    assert books.passages(['"Go," said Mr. Hale. "Now." J. Smith went.' * 1]) == ['"Go," said Mr. Hale. "Now." J. Smith went.']
    assert books.summary(book)["minutes"] >= 1


# ---------------------------------------------------------------- Calibre (answers as from Calibre 7.6)


def calibre(password: str = "", basic: bool = False):
    seen: list[httpx.Request] = []
    entry = {"title": "The Sea", "authors": ["A. Writer", "B. Other"], "series": "Tales", "series_index": 2.0,
             "formats": ["pdf", "epub"]}

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        if password and "authorization" not in r.headers:
            scheme = 'Basic realm="calibre"' if basic else 'Digest realm="calibre", nonce="abc", algorithm="MD5", qop="auth"'
            return httpx.Response(401, headers={"WWW-Authenticate": scheme})
        path = r.url.path
        if path == "/ajax/library-info":
            return httpx.Response(200, json={"library_map": {"old": "Old", "main": "Main"}, "default_library": "main"})
        if path == "/ajax/search":
            return httpx.Response(200, json={"total_num": 2, "book_ids": [7, 8]})
        if path == "/ajax/books":
            return httpx.Response(200, json={"7": entry, "8": {**entry, "title": "Odd", "formats": ["azw3"]}, "9": None})
        if path == "/get/epub/7/main":
            return httpx.Response(200, content=epub({"a.xhtml": "<p>Hello there.</p>"}))
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


def test_calibre_search_and_open():
    client, seen = calibre()
    c = books.Calibre("http://calibre.example:8080/", client=client)
    assert list(c.libraries()) == ["main", "old"]
    found = c.search("sea", "main")
    assert found["total"] == 2 and [b["format"] for b in found["books"]] == ["epub", None]
    book = c.book(7, "main")
    assert (book["title"], book["author"], book["series"]) == ("The Sea", "A. Writer, B. Other", "Tales, 2")
    with pytest.raises(books.BookError, match="convert"):
        c.book(8, "main")
    with pytest.raises(books.BookError, match="any more"):
        c.book(9, "main")
    assert {r.method for r in seen} == {"GET"}  # nothing is ever changed there


def test_calibre_sign_in():
    """Digest, never the bare password over plain http."""
    client, seen = calibre("secret")
    assert books.Calibre("http://calibre.example", "ann", "secret", client).libraries()
    assert all("secret" not in str(r.headers) for r in seen)
    with pytest.raises(books.BookError, match="user name"):
        books.Calibre("http://calibre.example", client=client).libraries()
    client, seen = calibre("secret", basic=True)
    with pytest.raises(books.BookError, match="unprotected"):
        books.Calibre("http://calibre.example", "ann", "secret", client).libraries()
    assert all("authorization" not in r.headers for r in seen)
    assert books.Calibre("https://calibre.example", "ann", "secret", client).libraries()
    for bad in ("", "calibre.example", "file:///x"):
        with pytest.raises(books.BookError):
            books.Calibre(bad)


# ---------------------------------------------------------------- the robot


class HomeRobot:
    """Runs the robot's script here, in a folder."""

    def __init__(self, home: Path) -> None:
        self._home = home

    def home(self) -> str:
        return str(self._home)

    def exec_stream(self, cmd, out, *, stdin_text=None, timeout=0, on_bytes=None):
        script = cmd.split(" -c ", 1)[1]
        import shlex
        r = subprocess.run([sys.executable, "-c", shlex.split(script)[0]], input=stdin_text, capture_output=True, text=True)
        out.write(r.stdout.encode())
        return r.returncode, r.stderr


@posix_only
def test_books_on_the_robot(tmp_path):
    robot = HomeRobot(tmp_path)
    assert robot_books.books(robot) == []
    book = books.convert("Sea.txt", "Ahoy there, caf\u00e9.".encode())
    there = robot_books.books(robot, add=book)
    assert [b["title"] for b in there] == ["Sea"] and there[0]["chapter"] == 0
    folder = tmp_path / robot_books.FOLDER
    assert json.loads((folder / f"{book['id']}.json").read_text())["chapters"] == book["chapters"]
    (folder / "bookmarks.json").write_text(json.dumps({book["id"]: {"chapter": 0, "passage": 0, "at": 5}}))
    assert robot_books.books(robot)[0]["chapter"] == 1
    with pytest.raises(daemon_swap.SwapError):
        robot_books.books(robot, delete="../settings")
    assert robot_books.books(robot, delete=book["id"]) == []
    assert json.loads((folder / "bookmarks.json").read_text()) == {}


def test_opening_books_in_studio(local, config):
    got = local.post("/api/books/open", files={"file": ("Sea.txt", b"Ahoy there.")}).json()
    assert got["title"] == "Sea" and got["start"] == "Ahoy there."
    bad = local.post("/api/books/open", files={"file": ("Sea.mobi", b"BOOKMOBI")})
    assert bad.status_code == 400 and "ePub" in bad.json()["detail"]
    assert local.get("/api/books/calibre").json() == {"url": "", "user": "", "passwordSet": False}
    assert local.post("/api/books/calibre", json={"url": "nonsense"}).status_code == 400
    local.post("/api/books/calibre", json={"url": "http://127.0.0.1:9", "user": "ann", "password": "pw"})
    view = local.get("/api/books/calibre").json()
    assert view["passwordSet"] and "doesn't answer" in view["error"] and "pw" not in (config.folder / "settings.json").read_text()
    local.post("/api/books/calibre", json={"url": "http://127.0.0.1:9", "user": "ann"})
    assert config.secrets.get("calibre_password") == "pw"
    local.post("/api/books/calibre", json={"url": "http://elsewhere.example", "user": "ann"})
    assert not config.secrets.get("calibre_password")  # not sent to another address
