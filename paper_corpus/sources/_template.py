"""TEMPLATE for a new listing source. Copy this file, rename the class, fill in `search`, and register it.

Worked example: an OpenReview source for ICLR. (Illustrative only: this file is not registered and its
code has not been run against the real API. Check the OpenReview API documentation before relying on it.)

Steps:
  1. Copy to sources/openreview.py and implement `search` (and `check_config`).
  2. Register it in sources/__init__.py:   REGISTRY["openreview"] = OpenReview()
  3. Use it in config.yaml:

        venues:
          iclr:
            name: ICLR
            listing: {source: openreview, venue_id: "ICLR.cc/{year}/Conference"}
            year_rule: pub_year
            fulltext: [open_pdf]                 # or a new fetcher, see fulltext/_template.py
            pdf_url_patterns: ["https://openreview.net/pdf?id={source_id}"]
            rules: {exclude_pub_types: []}       # OpenReview has no PubMed-style publication types

  4. Add an offline test in tests/ with a faked API answer (see tests/test_pipeline.py for the pattern).

Rules of thumb:
  * Yield complete META dicts: start from core.records.empty_meta(...) so every field exists.
  * Give every record an ID: a DOI if there is one, otherwise `source_id` (the site's own permanent ID).
  * Use ctx.http for every request (it handles politeness, retries and blocking for you).
  * If the list can't be retrieved completely, raise SearchIncomplete rather than returning part of it.
  * Respect the site's terms: prefer official APIs and bulk-download options over scraping web pages.
"""

from ..core.records import empty_meta
from .base import ListingSource, SearchIncomplete  # noqa: F401  (SearchIncomplete: raise it on partial lists)


class OpenReviewExample(ListingSource):
    """Sketch of an OpenReview listing source (not registered, not tested against the live API)."""

    name = "openreview_example"

    def check_config(self, venue_key, listing):
        if "venue_id" not in listing:
            raise ValueError(f"venue '{venue_key}': listing.venue_id is required, e.g. 'ICLR.cc/{{year}}/Conference'")

    def search(self, ctx, venue_key, venue, years):
        for year in range(years[0], years[1] + 1):
            venue_id = venue["listing"]["venue_id"].format(year=year)
            offset = 0
            while True:
                data = ctx.http.get_json("https://api2.openreview.net/notes",
                                         params={"content.venueid": venue_id, "offset": offset, "limit": 1000})
                if data is None:
                    raise SearchIncomplete(f"OpenReview page at offset {offset} failed for {venue_id}")
                notes = data.get("notes", [])
                for n in notes:
                    c = n.get("content", {})
                    yield empty_meta(
                        source_id=n["id"],
                        title=(c.get("title") or {}).get("value"),
                        authors=(c.get("authors") or {}).get("value", []),
                        abstract=(c.get("abstract") or {}).get("value"),
                        keywords=(c.get("keywords") or {}).get("value", []),
                        pub_year=year,
                        journal=venue.get("name"),
                        is_open_access=True,
                    )
                if len(notes) < 1000:
                    break
                offset += 1000
