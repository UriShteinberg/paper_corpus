"""Generality: a brand-new listing source and fetcher plug in without touching the pipeline.

This mimics adding a machine learning venue: papers have no DOI, only the site's own ID, no PubMed
publication types, and the text comes from a new fetcher.
"""

import pytest

from conftest import with_venues
from data import make_pdf
from paper_corpus import fulltext, sources
from paper_corpus.config import ConfigError
from paper_corpus.core import pipeline
from paper_corpus.core.context import Ctx
from paper_corpus.core.records import empty_meta
from paper_corpus.fulltext import Fetcher, Got, Miss
from paper_corpus.sources import ListingSource


class FakeConference(ListingSource):
    name = "fakeconf"

    def check_config(self, venue_key, listing):
        if "venue_id" not in listing:
            raise ValueError(f"venue '{venue_key}': listing.venue_id is required")

    def search(self, ctx, venue_key, venue, years):
        for i in range(4):
            yield empty_meta(source_id=f"forum{i}", title=f"Learning thing {i}", abstract="We learn.",
                             pub_year=2025, journal=venue["name"],
                             pub_types=["Workshop"] if i == 3 else [])


class FakePDFs(Fetcher):
    name = "fakepdfs"

    def can_try(self, meta, venue):
        return (True, "") if meta.get("source_id") else (False, "no_source_id")

    def fetch(self, ctx, meta, venue):
        if meta["source_id"] == "forum2":
            return Miss("withdrawn")
        return Got("pdf", make_pdf(), "fakepdfs", f"https://conf.example/pdf?id={meta['source_id']}")


@pytest.fixture
def plugins(monkeypatch):
    monkeypatch.setitem(sources.REGISTRY, "fakeconf", FakeConference())
    monkeypatch.setitem(fulltext.REGISTRY, "fakepdfs", FakePDFs())


def test_new_source_and_fetcher_end_to_end(cfg, plugins):
    cfg = with_venues(cfg, {"iclr": {"name": "ICLR", "listing": {"source": "fakeconf", "venue_id": "ICLR.cc/2025"},
                                     "fulltext": ["fakepdfs"], "min_words": 100,
                                     "rules": {"exclude_pub_types": ["workshop"]}}}, target_total=10)
    ctx = Ctx(cfg)
    pipeline.enumerate_candidates(ctx)
    assert ctx.state.count("iclr", eligible=1) == 3                   # the workshop paper is excluded
    assert ctx.state.get("fakeconf_forum3")["prefilter_reason"] == "pubtype:workshop"
    pipeline.fetch(ctx)
    assert ctx.state.count("iclr", "accepted") == 2
    assert ctx.state.get("fakeconf_forum2")["reason"] == "withdrawn"
    pipeline.export(ctx)
    assert (ctx.out / "text" / "iclr" / "fakeconf_forum0.md").exists()


def test_plugin_config_check_runs(cfg, plugins):
    with pytest.raises(ConfigError, match="listing.venue_id is required"):
        with_venues(cfg, {"iclr": {"listing": {"source": "fakeconf"}, "fulltext": ["fakepdfs"]}})
