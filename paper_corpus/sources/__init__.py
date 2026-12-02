"""Listing sources: where the list of a venue's papers comes from.

REGISTRY maps the `listing.source` value used in config.yaml to a source object. To add a source, write a
ListingSource subclass (see _template.py) and add one line here.
"""

from .base import ListingSource, SearchIncomplete
from .dblp import DBLP
from .europepmc import EuropePMC

__all__ = ["ListingSource", "SearchIncomplete", "REGISTRY"]

REGISTRY = {
    "europepmc": EuropePMC(),
    "dblp": DBLP(),
}
