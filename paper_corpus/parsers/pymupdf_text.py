"""Plain PDF text extraction with PyMuPDF: fast, no setup, but no structure.

A PDF only stores characters at positions on a page; it has no idea what a heading or a paragraph is. This
parser reads the text blocks page by page (skipping images), cuts the reference list at a "References"
heading and finds the abstract between "Abstract" and "Keywords". Everything else becomes ONE section without
a heading. Running page headers, footers and table cells can end up in the text.

It is the fallback when GROBID (parsers/grobid.py) is not running or fails. In the November 2026 run all
3,659 MEDINFO/MIE papers were parsed this way.
"""

import logging
import re

from ..core.util import norm

log = logging.getLogger(__name__)

_REFS = re.compile(r"\n\s*(References|REFERENCES|Bibliography)\s*\n")
_ABS = re.compile(r"Abstract[.:]?\s*(.+?)\n\s*(Keywords|Key words)", re.S | re.I)
# lines that are page furniture rather than content (IOS Press DOI stamp, copyright, open access notice)
_NOISE = re.compile(r"^(doi:10\.3233/SHTI|©\s*20\d\d|This article is published online with Open Access)", re.I)


def _open(pdf_bytes):
    try:
        import pymupdf
    except ImportError:  # older installs
        import fitz as pymupdf
    return pymupdf.open(stream=pdf_bytes, filetype="pdf")


def parse(pdf_bytes):
    """PDF bytes -> DOC with a single unheaded section, or None if no text could be read."""
    try:
        pdf = _open(pdf_bytes)
    except Exception as e:
        log.warning("PyMuPDF could not open PDF: %s", e)
        return None
    blocks = []
    for page in pdf:
        for b in page.get_text("blocks"):
            if len(b) > 6 and b[6] != 0:      # image block
                continue
            t = norm(b[4].replace("-\n", "").replace("\n", " "))
            if t and not _NOISE.match(t):
                blocks.append(t)
    text = "\n" + "\n".join(blocks) + "\n"
    refs = ""
    m = _REFS.search(text)
    if m:
        text, refs = text[:m.start()], text[m.end():]
    abstract = ""
    ma = _ABS.search(text)
    if ma:
        abstract = norm(ma.group(1))
        text = text[ma.end():]
    body = text.strip()
    if not body:
        return None
    return {"title": "", "abstract": abstract, "keywords": [], "article_type": None, "subjects": [],
            "license_url": None,
            "sections": [{"heading": "", "level": 1, "text": body.replace("\n", "\n\n")}],
            "references": [norm(r) for r in refs.split("\n") if norm(r)]}
