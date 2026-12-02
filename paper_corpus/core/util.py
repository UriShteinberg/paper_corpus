"""Small helpers shared by every module: paper IDs, text clean-up, safe XML parsing and logging."""

import html
import logging
import re
from datetime import datetime
from pathlib import Path

from lxml import etree
from tqdm import tqdm

_WS = re.compile(r"\s+")
_TAG = re.compile(r"<[^>]+>")


def norm(text):
    """Collapse every run of whitespace (spaces, tabs, newlines) into one space and trim the ends."""
    if not text:
        return ""
    return _WS.sub(" ", text).strip()


def strip_tags(text):
    """Remove HTML tags and decode entities: '<i>Deep</i> learning &amp; X' -> 'Deep learning & X'."""
    if not text:
        return ""
    return norm(html.unescape(_TAG.sub(" ", text)))


def _safe(s):
    return re.sub(r"[^a-z0-9]+", "_", str(s).lower()).strip("_")


def paper_id_for(doi=None, pmid=None, pmcid=None, source_id=None, source=None):
    """Return the paper's stable ID, used as the database key and as its file name.

    The DOI is preferred because it is global and permanent. Every character that is not a letter or digit
    becomes '_':  '10.1038/s41746-024-01009-8'  ->  '10_1038_s41746_024_01009_8'.
    Without a DOI the PMCID, then the PMID, then a listing source's own ID (e.g. an OpenReview forum ID) is
    used. A record with none of these cannot be tracked and raises ValueError.
    """
    if doi:
        return _safe(doi)
    if pmcid:
        return "pmc_" + pmcid.lower().replace("pmc", "")
    if pmid:
        return f"pmid_{pmid}"
    if source_id:
        return f"{_safe(source or 'src')}_{_safe(source_id)}"
    raise ValueError("record has no identifier")


_PARSER = etree.XMLParser(recover=True, resolve_entities=False, no_network=True, huge_tree=True)


def parse_xml(data):
    """Parse XML bytes safely and strip namespaces, so code can look for 'title' instead of '{ns}title'.

    The parser never fetches anything from the network, does not expand entities (protection against
    malicious files), and recovers from small errors instead of failing on them.
    """
    root = etree.fromstring(data, parser=_PARSER)
    if root is None:
        return None
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        if "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
        for k in list(el.attrib):
            if "}" in k:
                el.attrib[k.split("}", 1)[1]] = el.attrib.pop(k)
    return root


def text_of(el):
    """All the text inside an XML element (including its children), with whitespace normalised."""
    if el is None:
        return ""
    return norm("".join(el.itertext()))


def remove_keep_tail(el):
    """Delete an XML element but keep the text that follows it.

    In XML, the words after a tag belong to that tag (its 'tail'). Removing a <fig> naively would also delete
    the sentence that continues after the figure; this moves the tail to the previous element first.
    """
    parent = el.getparent()
    if parent is None:
        return
    tail = el.tail
    if tail:
        prev = el.getprevious()
        if prev is not None:
            prev.tail = (prev.tail or "") + tail
        else:
            parent.text = (parent.text or "") + tail
    parent.remove(el)


class TqdmHandler(logging.Handler):
    """Logging handler that prints above the progress bars instead of breaking them."""

    def emit(self, record):
        try:
            tqdm.write(self.format(record))
        except Exception:  # pragma: no cover
            self.handleError(record)


def setup_logging(log_dir: Path, run_name: str):
    """Send every message to a new log file (DEBUG and up) and the important ones to the console (INFO and up).

    Each run gets its own file, e.g. work/logs/20261125_125108_fetch.log. Returns the file path.
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"{datetime.now():%Y%m%d_%H%M%S}_{run_name}.log"
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.DEBUG)
    fh = logging.FileHandler(path, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    ch = TqdmHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    root.addHandler(fh)
    root.addHandler(ch)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    return path
