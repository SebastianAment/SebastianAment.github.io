"""Tests for the public résumé link.

These lock in four things:
  1. The résumé PDF exists and is linked from the header nav, the mobile menu and the About section, opening in a new
     tab as a PDF.
  2. Search engines and AI readers can find it (sitemap.xml, llms.txt).
  3. The résumé is the only document published: no other PDFs and no document sources.
  4. The public PDF carries no personal details beyond its public links, and no build timestamp.

The PDF checks use only the standard library: they inflate the PDF's compressed streams and search the link
annotations, the document info and the text drawn on the page.
"""

import os
import re
import subprocess
import zlib

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..")
PDF_REL = "media/Sebastian_Ament_Resume.pdf"
PDF_URL = "https://sebastianament.github.io/" + PDF_REL


def read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


@pytest.fixture(scope="module")
def index_html():
    return read("index.html")


@pytest.fixture(scope="module")
def pdf_bytes():
    with open(os.path.join(ROOT, PDF_REL), "rb") as f:
        return f.read()


def resume_links(html):
    """All <a> tags that point at the résumé PDF."""
    return re.findall(r'<a\b[^>]*href="%s"[^>]*>.*?</a>' % re.escape(PDF_REL), html, flags=re.S)


# ── 1. Linked where readers look for it ─────────────────────────────────────

def test_pdf_exists():
    with open(os.path.join(ROOT, PDF_REL), "rb") as f:
        assert f.read(5) == b"%PDF-"


@pytest.mark.parametrize("region, start, end", [
    ("header nav", '<header class="glass">', "</header>"),
    ("mobile menu", '<nav class="overlay-nav">', "</nav>"),
    ("About section", '<section id="about"', "</section>"),
])
def test_linked_from(index_html, region, start, end):
    i = index_html.index(start)
    block = index_html[i:index_html.index(end, i)]
    assert resume_links(block), f"the {region} should link the résumé PDF"


def test_links_open_pdf_in_new_tab(index_html):
    links = resume_links(index_html)
    assert len(links) >= 3
    for a in links:
        assert 'target="_blank"' in a and 'rel="noopener"' in a, a
        assert 'type="application/pdf"' in a, a


# ── 2. Discoverable ─────────────────────────────────────────────────────────

def test_listed_in_sitemap_and_llms():
    assert f"<loc>{PDF_URL}</loc>" in read("sitemap.xml")
    assert PDF_URL in read("llms.txt")


# ── 3. Only the résumé is published ─────────────────────────────────────────

def tracked_files():
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return out.splitlines()


def test_only_the_resume_is_published():
    files = tracked_files()
    assert [f for f in files if f.lower().endswith(".pdf")] == [PDF_REL], "the résumé should be the only PDF"
    sources = [f for f in files if re.search(r"\.(tex|sty|cls|bib|bbl)$", f)]
    assert not sources, f"document sources must not be published: {sources}"


# ── 4. No personal details in the public PDF ────────────────────────────────

def inflate_streams(data):
    """Decompressed contents of every FlateDecode stream (content streams, object streams with annotations)."""
    out = []
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", data, flags=re.S):
        try:
            out.append(zlib.decompress(m.group(1)))
        except zlib.error:
            pass  # not Flate-compressed (fonts may use other filters)
    return out


def drawn_text(streams):
    """Text drawn with TJ/Tj, with kerning gaps removed, so words split for kerning are whole again."""
    parts = []
    for s in streams:
        for arr in re.findall(rb"\[(.*?)\]\s*TJ", s, flags=re.S):
            parts.append(b"".join(re.findall(rb"\(((?:\\.|[^\\)])*)\)", arr)))
        parts += re.findall(rb"\(((?:\\.|[^\\)])*)\)\s*Tj", s)
    return b" ".join(parts).decode("latin-1")


def test_helpers_see_page_text(pdf_bytes):
    # Guard against the checks below passing vacuously: the extractor must find known words.
    text = drawn_text(inflate_streams(pdf_bytes)).lower()
    assert "learn2design" in text and "cornell" in text


def test_no_email_address(pdf_bytes):
    streams = inflate_streams(pdf_bytes)
    everything = pdf_bytes + b"".join(streams)
    assert b"mailto:" not in everything, "the public PDF must not link an email address"
    assert "@" not in drawn_text(streams), "the public PDF must not show an email address"


@pytest.mark.parametrize("term", ["citizen", "nationality", "passport", "date of birth", "phone"])
def test_no_personal_details(pdf_bytes, term):
    assert term not in drawn_text(inflate_streams(pdf_bytes)).lower()


def test_no_build_timestamp(pdf_bytes):
    everything = pdf_bytes + b"".join(inflate_streams(pdf_bytes))
    assert b"/CreationDate" not in everything and b"/ModDate" not in everything
