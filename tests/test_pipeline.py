"""End-to-end runs with faked network calls: enumerate -> fetch -> export, fallbacks, resumability."""

import json

import pytest

from conftest import with_venues
from data import ELS_XML, JATS_RESEARCH, JATS_REVIEW, epmc_record, make_pdf
from paper_corpus.core import pipeline
from paper_corpus.core.context import Ctx
from paper_corpus.core.http import Http
from paper_corpus.fulltext import elsevier, open_pdf, pmc
from paper_corpus.sources import SearchIncomplete, europepmc


def fake_search(recs_by_query):
    """Replace Europe PMC search: the venue query is the text inside the first parentheses."""
    return lambda http, q, desc="": iter(recs_by_query.get(q.split(")")[0][1:], []))


def test_end_to_end(cfg, monkeypatch):
    recs = {
        "JX": [epmc_record(i, "Journal X", 2024 + i % 3) for i in range(8)]
              + [epmc_record(50, "Journal X", 2025, pubtype="Review"), epmc_record(51, "Journal X", 2022)],
        "SHTI": [epmc_record(100 + i, "Stud Health", 2024, pmcid=False, volume="316", pages=f"{10*i}-{10*i+4}")
                 for i in range(5)]
                + [epmc_record(120, "Stud Health", 2024, pmcid=False, volume="999", pages="1-5"),
                   epmc_record(121, "Stud Health", 2024, pmcid=False, volume="316", pages="1-2")],
        "BR": [epmc_record(200 + i, "Broken", 2025) for i in range(10)],
    }
    monkeypatch.setattr(europepmc, "search_all", fake_search(recs))

    def fake_xml(http, pmcid):
        n = int(pmcid[3:]) - 9000
        if n >= 200:
            return None                        # venue whose full text never resolves -> dropped
        return JATS_REVIEW if n == 3 else JATS_RESEARCH   # one hidden review gets rejected after fetch
    monkeypatch.setattr(europepmc, "fulltext_xml", fake_xml)
    monkeypatch.setattr(open_pdf, "get_pdf", lambda http, meta, email, s, m: (make_pdf(), f"https://x/{meta['doi']}.pdf", "direct"))

    ctx = Ctx(cfg)
    pipeline.enumerate_candidates(ctx)
    assert ctx.state.count("jx", eligible=1) == 8
    assert ctx.state.count("mie") == 6            # volume 999 never stored
    assert ctx.state.count("mie", eligible=1) == 5

    pipeline.fetch(ctx)
    acc = {v: ctx.state.count(v, "accepted") for v in cfg["venues"]}
    assert acc["broken"] == 0 and sum(acc.values()) == 7
    assert acc["mie"] == 5 or acc["jx"] >= 3      # water-filling after the broken venue drops
    assert ctx.state.count("jx", "rejected") <= 1
    assert ctx.state.count("broken", "failed") == 3   # dropped after max_failures_before_drop

    # resumable: a larger target continues, never re-fetching accepted papers
    pipeline.fetch(ctx, target=12)
    assert ctx.state.count(status="accepted") == 12   # 7 jx research + 5 mie
    pipeline.export(ctx)
    lines = (ctx.out / "papers.jsonl").read_text().splitlines()
    assert len(lines) == 12
    rec = json.loads(lines[0])
    assert rec["full_text"].startswith("## Abstract") and rec["n_words"] > 300
    assert "TABLE CELL" not in rec["full_text"]
    assert (ctx.out / "metadata.csv").read_text().count("\n") == 13
    assert len(list((ctx.out / "text").rglob("*.md"))) == 12
    card = (ctx.out / "README.md").read_text()
    assert "| mie |" in card
    mie = [json.loads(ln) for ln in lines if json.loads(ln)["venue"] == "mie"]
    assert mie[0]["source_url"].startswith("https://x/") and mie[0]["parser"] == "pymupdf"


def test_elsevier_fallback_and_disabled_venue(cfg, monkeypatch):
    cfg = with_venues(cfg, {
        "lancet": {"name": "Lancet DH", "listing": {"source": "europepmc", "query": "L"}, "fulltext": ["pmc", "elsevier"]},
        "off": {"name": "Off", "listing": {"source": "europepmc", "query": "O"}, "fulltext": ["pmc"], "enabled": False},
    }, target_total=4)
    monkeypatch.setattr(europepmc, "search_all", fake_search({"L": [epmc_record(i, "Lancet", 2025, pmcid=(i < 2)) for i in range(4)]}))
    monkeypatch.setattr(europepmc, "fulltext_xml", lambda http, pmcid: JATS_RESEARCH)
    monkeypatch.setattr(elsevier, "fetch_xml", lambda http, doi, memo: (ELS_XML, ""))
    ctx = Ctx(cfg)
    assert list(ctx.venues) == ["lancet"]
    pipeline.enumerate_candidates(ctx)
    pipeline.fetch(ctx)
    rows = {r["paper_id"]: (r["parser"], r["via"]) for r in ctx.state.rows("accepted")}
    assert sorted(rows.values()) == [("elsevier", "elsevier_api")] * 2 + [("jats", "europepmc")] * 2
    assert any(p.name.endswith(".elsevier.xml") for p in (ctx.work / "cache/xml").iterdir())


def test_failure_reason_is_the_last_fetchers(cfg, monkeypatch):
    cfg = with_venues(cfg, {"lancet": {"name": "L", "listing": {"source": "europepmc", "query": "L"},
                                       "fulltext": ["pmc", "elsevier"]}}, target_total=1)
    monkeypatch.setattr(europepmc, "search_all", fake_search({"L": [epmc_record(1, "L", 2025)]}))
    monkeypatch.setattr(europepmc, "fulltext_xml", lambda http, pmcid: None)
    monkeypatch.setattr(elsevier, "fetch_xml", lambda http, doi, memo: (None, "elsevier_unauthorized_403"))
    ctx = Ctx(cfg)
    pipeline.enumerate_candidates(ctx)
    pipeline.fetch(ctx)
    row = ctx.state.rows("failed")[0]
    assert row["reason"] == "elsevier_unauthorized_403"


def test_efetch_is_tried_first_and_oa_filter(cfg, monkeypatch):
    wrapped = b"<pmc-articleset>" + JATS_RESEARCH.split(b"?>", 1)[1].split(b">", 1)[1] + b"</pmc-articleset>"
    calls = []
    monkeypatch.setattr(pmc, "ncbi_xml", lambda http, pmcid, email: calls.append("ncbi") or wrapped)
    monkeypatch.setattr(europepmc, "fulltext_xml", lambda http, pmcid: calls.append("epmc") or None)
    cfg = with_venues(cfg, {"jx": {"name": "J", "listing": {"source": "europepmc", "query": "JX"}, "fulltext": ["pmc"]}},
                      target_total=2)
    recs = [epmc_record(i, "J", 2025) for i in range(2)] + [{**epmc_record(9, "J", 2025), "isOpenAccess": "N"}]
    monkeypatch.setattr(europepmc, "search_all", fake_search({"JX": recs}))
    ctx = Ctx(cfg)
    pipeline.enumerate_candidates(ctx)
    assert ctx.state.count("jx", eligible=1) == 2
    assert ctx.state.count("jx", eligible=0) == 1
    pipeline.fetch(ctx)
    assert calls == ["ncbi", "ncbi"]
    assert {r["via"] for r in ctx.state.rows("accepted")} == {"ncbi_efetch"}


def test_shared_query_is_searched_once(cfg, monkeypatch):
    n = []
    recs = [epmc_record(1, "S", 2024, pmcid=False, volume="316", pages="1-5"),
            epmc_record(2, "S", 2024, pmcid=False, volume="310", pages="1-5")]
    monkeypatch.setattr(europepmc, "search_all", lambda http, q, desc="": n.append(q) or iter(recs))
    shti = {"listing": {"source": "europepmc", "query": "SHTI"}, "year_rule": "volume_map", "fulltext": ["open_pdf"]}
    cfg = with_venues(cfg, {"a": {**shti, "volumes": {316: 2024}}, "b": {**shti, "volumes": {310: 2024}}})
    ctx = Ctx(cfg)
    pipeline.enumerate_candidates(ctx)
    assert len(n) == 1
    assert ctx.state.count("a") == 1 and ctx.state.count("b") == 1


def test_enumerate_keeps_other_venues_when_one_search_fails(cfg, monkeypatch):
    cfg = with_venues(cfg, {k: {"name": k, "listing": {"source": "europepmc", "query": k}, "fulltext": ["pmc"]}
                            for k in ("A", "B")})

    def search(http, q, desc=""):
        if q.startswith("(B"):
            raise SearchIncomplete("boom")
        return iter([epmc_record(1, "A", 2025)])
    monkeypatch.setattr(europepmc, "search_all", search)
    ctx = Ctx(cfg)
    assert pipeline.enumerate_candidates(ctx) == ["B"]
    assert ctx.state.count("A", eligible=1) == 1 and ctx.state.count("B") == 0


def test_search_incomplete_is_loud(monkeypatch):
    http = Http("t@x.org", {"default": 0})
    pages = iter([{"hitCount": 3, "nextCursorMark": "c1", "resultList": {"result": [{"id": 1}, {"id": 2}]}}])
    monkeypatch.setattr(http, "get_json", lambda url, params=None, timeout=None: next(pages, None))
    got = []
    with pytest.raises(SearchIncomplete):
        for r in europepmc.search_all(http, "Q"):
            got.append(r)
    assert len(got) == 2


def test_search_small_hitcount_gap_is_ok(monkeypatch):
    http = Http("t@x.org", {"default": 0})
    pages = iter([{"hitCount": 102, "nextCursorMark": "c1", "resultList": {"result": [{"id": i} for i in range(100)]}},
                  {"hitCount": 102, "nextCursorMark": "c1", "resultList": {"result": []}}])
    monkeypatch.setattr(http, "get_json", lambda url, params=None, timeout=None: next(pages, None))
    assert len(list(europepmc.search_all(http, "Q"))) == 100


def test_rerunning_enumerate_keeps_status(cfg, monkeypatch):
    cfg = with_venues(cfg, {"jx": {"name": "J", "listing": {"source": "europepmc", "query": "JX"}, "fulltext": ["pmc"]}},
                      target_total=1)
    rec = epmc_record(1, "J", 2025)
    monkeypatch.setattr(europepmc, "search_all", fake_search({"JX": [rec]}))
    monkeypatch.setattr(europepmc, "fulltext_xml", lambda http, pmcid: JATS_RESEARCH)
    ctx = Ctx(cfg)
    pipeline.enumerate_candidates(ctx)
    pipeline.fetch(ctx)
    monkeypatch.setattr(europepmc, "search_all", fake_search({"JX": [{**rec, "citedByCount": 99}]}))
    pipeline.enumerate_candidates(ctx)
    row = ctx.state.rows("accepted")[0]
    assert json.loads(row["meta_json"])["cited_by_count"] == 99 and ctx.state.count() == 1
