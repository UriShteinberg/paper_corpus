import pytest

from mi_corpus import elsevier, ncbi


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """No real network in tests: NCBI efetch misses by default (tests fall back to the faked Europe PMC),
    and Elsevier's per-run refusal memory starts empty."""
    monkeypatch.setattr(ncbi, "pmc_xml", lambda http, pmcid, email: None)
    elsevier._refused.clear()
    yield
    elsevier._refused.clear()
