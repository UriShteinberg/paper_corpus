"""The interface every listing source implements.

A listing source answers one question: "which papers does this venue have in these years?". It returns
metadata only (see core/records.py, META), never full text. Choosing a listing source for a venue is one line
of config.yaml:

    venues:
      npj_dm:
        listing: {source: europepmc, query: 'JOURNAL:"NPJ Digit Med"'}
"""


class SearchIncomplete(RuntimeError):
    """Raise this when a listing could not be retrieved completely.

    `enumerate` then leaves that venue untouched (its earlier data stays) and names it in a warning, instead of
    saving a partial list as if it were the whole venue. (mi_corpus v0.5 once lost npj 2020 to 2023 that way.)
    """


class ListingSource:
    """Base class for listing sources. Subclass it, set `name`, implement `search`, then register an instance
    in sources/__init__.py."""

    #: the value used for `listing.source` in config.yaml
    name = "base"

    def check_config(self, venue_key, listing):
        """Raise ValueError with a readable message if the venue's `listing:` block is incomplete."""

    def search(self, ctx, venue_key, venue, years):
        """Yield one META dict per paper of the venue (core/records.py).

        Args:
            ctx:       the run's Ctx (ctx.http for requests, ctx.memo to cache results between venues)
            venue_key: the venue's key in config.yaml, e.g. "npj_dm"
            venue:     the venue's config dict; `venue["listing"]` holds this source's settings
            years:     (first_year, last_year), inclusive. Returning a few records outside the range is fine:
                       the rules drop them with reason out_of_year_range.

        Raise SearchIncomplete if the full list could not be retrieved.
        """
        raise NotImplementedError
