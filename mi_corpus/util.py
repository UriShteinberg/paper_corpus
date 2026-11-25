import html
import logging
import re
from pathlib import Path

from lxml import etree
from tqdm import tqdm

_WS = re.compile(r"\s+")
_TAG = re.compile(r"<[^>]+>")


def norm(text):
    """Collapse whitespace."""
    if not text:
        return ""
    return _WS.sub(" ", text).strip()


def strip_tags(text):
    if not text:
        return ""
    return norm(html.unescape(_TAG.sub(" ", text)))


def paper_id_for(doi=None, pmid=None, pmcid=None):
    if doi:
        return re.sub(r"[^a-z0-9]+", "_", doi.lower()).strip("_")
    if pmcid:
        return "pmc_" + pmcid.lower().replace("pmc", "")
    if pmid:
        return f"pmid_{pmid}"
    raise ValueError("record has no identifier")


_PARSER = etree.XMLParser(recover=True, resolve_entities=False, no_network=True, huge_tree=True)


def parse_xml(data):
    """Parse XML bytes and strip namespaces from tags and attributes."""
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
    if el is None:
        return ""
    return norm("".join(el.itertext()))


def remove_keep_tail(el):
    """Remove an element from the tree without losing the text that follows it."""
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
    def emit(self, record):
        try:
            tqdm.write(self.format(record))
        except Exception:  # pragma: no cover
            self.handleError(record)


def setup_logging(log_dir: Path, run_name: str):
    log_dir.mkdir(parents=True, exist_ok=True)
    from datetime import datetime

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
