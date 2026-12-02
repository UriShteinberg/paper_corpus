"""The interface every full-text fetcher implements.

A fetcher answers: "can I get this paper's text, and if so, here it is". Each venue lists the fetchers to try,
in order, in config.yaml:

    fulltext: [pmc, elsevier]     # try PubMed Central first, then the Elsevier API

`fetch` walks that list for each paper. The first fetcher that returns a Got wins; if all of them miss, the
paper is marked failed with the last miss's reason. `enumerate` also asks every fetcher's `can_try` before a
paper is made eligible, so papers that no fetcher could ever get are excluded without any download.
"""

from dataclasses import dataclass


@dataclass
class Got:
    """A successful download.

    kind     what the content is, which decides the parser: 'jats' (JATS XML), 'elsevier_xml', or 'pdf'
    content  the raw bytes
    via      short label recorded in the database and the export, e.g. 'ncbi_efetch', 'direct'
    url      where the content came from (optional, exported as source_url)
    """
    kind: str
    content: bytes
    via: str
    url: str = None


@dataclass
class Miss:
    """No text from this fetcher. `reason` is recorded if no later fetcher succeeds, e.g. 'no_fulltext_xml'."""
    reason: str


class Fetcher:
    """Base class for full-text fetchers. Subclass it, set `name`, implement both methods, and register an
    instance in fulltext/__init__.py."""

    #: the name used in a venue's `fulltext:` list
    name = "base"

    def can_try(self, meta, venue):
        """Cheap check on metadata only (no network): could this fetcher possibly get the paper?

        Returns (True, "") or (False, reason), e.g. (False, "no_pmcid"). Used by the eligibility rules.
        """
        raise NotImplementedError

    def fetch(self, ctx, meta, venue):
        """Download the paper's text. Returns Got(...) or Miss(reason). Must not raise for ordinary failures."""
        raise NotImplementedError
