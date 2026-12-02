"""The Elsevier Article Retrieval API, for Elsevier journals' open access papers not (yet) in PMC.

Needs a free personal key from https://dev.elsevier.com in the ELSEVIER_API_KEY environment variable. Without
an institutional entitlement the API only returns open access full text. In the November 2026 run the key was
refused from a home network (403), so The Lancet Digital Health only has its PMC-deposited papers.

After the first refusal (401/403) Elsevier is skipped for the rest of the run: one refusal means they all will.
The XML is parsed by parsers/elsevier_xml.py.
"""

import logging
import os

from .base import Fetcher, Got, Miss

log = logging.getLogger(__name__)
API = "https://api.elsevier.com/content/article/doi/{doi}"


def fetch_xml(http, doi, memo):
    """Return (xml_bytes, "") or (None, reason). `memo` is the run's shared memory (ctx.memo)."""
    key = os.environ.get("ELSEVIER_API_KEY")
    if not key:
        return None, "no_elsevier_api_key"
    if memo.get("elsevier_refused"):
        return None, memo["elsevier_refused"]
    r = http.get(API.format(doi=doi), params={"httpAccept": "text/xml"},
                 headers={"X-ELS-APIKey": key, "Accept": "text/xml"}, retries=2)
    if r is None:
        return None, "elsevier_request_failed"
    if r.status_code in (401, 403):
        memo["elsevier_refused"] = f"elsevier_unauthorized_{r.status_code}"
        log.warning(
            "Elsevier API refused the key (%d); skipping Elsevier for the rest of this run", r.status_code)
        return None, memo["elsevier_refused"]
    if not r.ok:
        return None, f"elsevier_http_{r.status_code}"
    if b"originalText" not in r.content:
        return None, "elsevier_no_fulltext"
    return r.content, ""


class Elsevier(Fetcher):
    """Full-text XML from the Elsevier API (needs ELSEVIER_API_KEY)."""

    name = "elsevier"

    def can_try(self, meta, venue):
        return (True, "") if meta.get("doi") else (False, "no_doi")

    def fetch(self, ctx, meta, venue):
        xml, why = fetch_xml(ctx.http, meta["doi"], ctx.memo)
        if xml is None:
            return Miss(why)
        return Got("elsevier_xml", xml, "elsevier_api")
