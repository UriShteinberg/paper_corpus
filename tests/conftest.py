"""Test setup. No test touches the network: every call to an outside service is replaced by a fake."""

import pytest

from paper_corpus.config import prepare
from paper_corpus.fulltext import pmc
from paper_corpus.parsers import grobid


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """NCBI efetch misses by default (tests fall back to a faked Europe PMC) and GROBID is 'not running'."""
    monkeypatch.setattr(pmc, "ncbi_xml", lambda http, pmcid, email: None)
    monkeypatch.setattr(grobid, "alive", lambda base: False)
    monkeypatch.delenv("BRIGHTDATA_API_KEY", raising=False)
    monkeypatch.delenv("BRIGHTDATA_ZONE", raising=False)


@pytest.fixture
def cfg(tmp_path):
    """A small three-venue config in the OLD mi_corpus style (query/route), which prepare() upgrades."""
    return prepare({
        "contact_email": "t@example.org", "years": [2024, 2026], "target_total": 7, "seed": 1, "min_words": 300,
        "max_failures_before_drop": 3,
        "paths": {"work_dir": str(tmp_path / "work"), "dataset_dir": str(tmp_path / "dataset"),
                  "books_dir": str(tmp_path / "books")},
        "grobid": {"url": "http://localhost:1"}, "rate_limits": {"default": 0},
        "venues": {
            "jx": {"name": "Journal X", "query": "JX", "year_rule": "pub_year", "route": "pmc"},
            "mie": {"name": "MIE", "query": "SHTI", "year_rule": "volume_map", "volumes": {316: 2024},
                    "route": "pdf", "min_pages": 4},
            "broken": {"name": "Broken", "query": "BR", "year_rule": "pub_year", "route": "pmc"},
        },
    })


def with_venues(cfg, venues, **extra):
    """Copy of cfg with a different venue set (new-style venue blocks are checked again)."""
    raw = {k: v for k, v in cfg.items() if k != "venues"}
    raw.update(extra)
    raw["venues"] = venues
    return prepare(raw)
