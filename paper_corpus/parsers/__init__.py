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


def pdf_to_doc(ctx, pid, pdf_bytes, grobid_ok, tei=None):
    """PDF bytes -> (doc, parser_label).

    The PDF is always saved to work/cache/pdf/<pid>.pdf so `reparse` and `grobid-trial` can work offline later.
    If `tei` is given (already obtained from GROBID, e.g. by a parallel `reparse`), it is used directly.
    """
    keep = ctx.cfg.get("keep_raw_cache", True)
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
    return doc, parser
