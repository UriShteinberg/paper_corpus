"""Full-text fetchers: where a paper's text comes from.

REGISTRY maps the names used in a venue's `fulltext:` list to fetcher objects. The whole-volume route
(volumes.py) is separate because it works on books, not on single papers; venues opt in with `volume_files:`.
"""

from .arxiv import ArXiv
from .base import Fetcher, Got, Miss
from .elsevier import Elsevier
from .open_pdf import OpenPDF
from .pmc import PMC

__all__ = ["Fetcher", "Got", "Miss", "REGISTRY", "chain"]

REGISTRY = {
    "pmc": PMC(),
    "elsevier": Elsevier(),
    "open_pdf": OpenPDF(),
    "arxiv": ArXiv(),
}


def chain(venue):
    """The fetcher objects for a venue, in the order listed in its `fulltext:` setting."""
    return [REGISTRY[name] for name in venue.get("fulltext") or []]
