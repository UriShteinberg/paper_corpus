"""Parsers: raw file -> DOC (clean sections of plain text; see core/records.py).

    kind 'jats'          -> parsers/jats.py          parser label "jats"
    kind 'elsevier_xml'  -> parsers/elsevier_xml.py  parser label "elsevier"
    kind 'pdf'           -> GROBID if running (parser "grobid"), else PyMuPDF ("pymupdf"); if neither finds
                            any text, the PDF itself is kept (parser "pdf_only")

The parser label is stored with every paper, so you can always tell how its text was made.
"""

from ..core.records import empty_doc
from . import elsevier_xml, grobid, jats, pymupdf_text

XML_PARSERS = {
    "jats": (jats.parse, "jats", "xml"),
    "elsevier_xml": (elsevier_xml.parse, "elsevier", "elsevier.xml"),
}


def parse_xml_kind(kind, content):
    """(doc, parser_label, cache_suffix) for an XML kind. doc is None if parsing failed."""
    fn, label, suffix = XML_PARSERS[kind]
    return fn(content), label, suffix


def first_pages(pdf_bytes, max_pages):
    """Keep only the first `max_pages` pages of a PDF (None or a short PDF: unchanged).

    ML papers put 8-10 pages of main text first, then references, then often 20+ pages of appendix. Cutting
    before GROBID saves most of its time; the appendix would be dropped anyway.
    """
    if not max_pages:
        return pdf_bytes
    try:
        doc = pymupdf_text._open(pdf_bytes)
        if len(doc) <= max_pages:
            return pdf_bytes
        doc.select(list(range(max_pages)))
        return doc.tobytes()
    except Exception:
        return pdf_bytes


def pdf_to_doc(ctx, pid, pdf_bytes, grobid_ok, tei=None, max_pages=None):
    """PDF bytes -> (doc, parser_label).

    The PDF is saved to work/cache/pdf/<pid>.pdf (unless `keep_pdfs: false`, used for the large ML corpus:
    GROBID's TEI output is kept instead, which is enough for `reparse`). If `tei` is given (already obtained
    from GROBID, e.g. by a parallel `reparse`), it is used directly. `max_pages` cuts the PDF first.
    """
    keep = ctx.cfg.get("keep_raw_cache", True)
    pdf_bytes = first_pages(pdf_bytes, max_pages)
    if ctx.cfg.get("keep_pdfs", True):
        (ctx.work / "cache/pdf" / f"{pid}.pdf").write_bytes(pdf_bytes)
    doc, parser = None, None
    if tei is None and grobid_ok:
        tei = grobid.process(ctx.cfg["grobid"]["url"], pdf_bytes, timeout=int(ctx.cfg["grobid"].get("timeout", 180)))
    if tei:
        if keep:
            (ctx.work / "cache/tei" / f"{pid}.tei.xml").write_bytes(tei)
        doc, parser = grobid.parse(tei), "grobid"
    if not doc or not doc.get("sections"):
        doc, parser = pymupdf_text.parse(pdf_bytes), "pymupdf"
    if not doc or not doc.get("sections"):
        doc, parser = empty_doc(), "pdf_only"
        if not ctx.cfg.get("keep_pdfs", True):      # pdf_only papers are exported as PDFs: always keep those
            (ctx.work / "cache/pdf" / f"{pid}.pdf").write_bytes(pdf_bytes)
    return doc, parser
