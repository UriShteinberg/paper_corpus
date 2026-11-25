"""Tests for v0.2 changes: Elsevier fallback, title rule, host blocking, disabled venues."""

import json

import requests

from mi_corpus import elsevier, europepmc, pipeline
from mi_corpus.filters import TITLE_DENY, postfilter, prefilter
from mi_corpus.http import Http

from test_pipeline import JATS_RESEARCH, LOREM, cfg, epmc_record  # noqa: F401  (fixture reuse)

ELS_XML = f"""<?xml version="1.0"?>
<full-text-retrieval-response xmlns="http://www.elsevier.com/xml/svapi/article/dtd"
 xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:ce="http://www.elsevier.com/xml/common/dtd"
 xmlns:xocs="http://www.elsevier.com/xml/xocs/dtd" xmlns:ja="http://www.elsevier.com/xml/ja/dtd">
<coredata><dc:title>Deep learning for sepsis alerts: a multicentre cohort study</dc:title></coredata>
<originalText><xocs:doc><xocs:meta><xocs:document-subtype>fla</xocs:document-subtype></xocs:meta>
<xocs:serial-item><ja:article><ja:head>
 <ce:abstract class="author"><ce:abstract-sec><ce:section-title>Background</ce:section-title>
   <ce:simple-para>Sepsis is common.</ce:simple-para></ce:abstract-sec>
   <ce:abstract-sec><ce:section-title>Findings</ce:section-title><ce:simple-para>AUROC 0.8.</ce:simple-para></ce:abstract-sec></ce:abstract>
 <ce:abstract class="graphical"><ce:abstract-sec><ce:simple-para>GRAPHICAL</ce:simple-para></ce:abstract-sec></ce:abstract>
 <ce:keywords><ce:keyword><ce:text>sepsis</ce:text></ce:keyword></ce:keywords>
</ja:head><ja:body><ce:sections>
 <ce:section><ce:label>1</ce:label><ce:section-title>Introduction</ce:section-title>
   <ce:para>{LOREM} as shown in <ce:float-anchor refid="f1"/>figure 1.</ce:para></ce:section>
 <ce:section><ce:section-title>Methods</ce:section-title><ce:para>{LOREM}</ce:para>
   <ce:section><ce:section-title>Cohort</ce:section-title><ce:para>Adults only.</ce:para>
   <ce:table><ce:caption>TABLE TEXT</ce:caption></ce:table>
   <ce:figure><ce:caption>FIGURE TEXT</ce:caption></ce:figure></ce:section></ce:section>
</ce:sections></ja:body>
<ja:tail><ce:bibliography><ce:bibliography-sec><ce:bib-reference><ce:label>1</ce:label>
 <ce:other-ref><ce:textref>Singer M. Sepsis-3. JAMA 2016.</ce:textref></ce:other-ref></ce:bib-reference>
</ce:bibliography-sec></ce:bibliography></ja:tail></ja:article></xocs:serial-item></xocs:doc></originalText>
</full-text-retrieval-response>""".encode()


def test_elsevier_parse():
    d = elsevier.parse(ELS_XML)
    assert d["title"].startswith("Deep learning for sepsis")
    assert d["article_type"] == "research-article"
    assert d["abstract"] == "Background: Sepsis is common.\nFindings: AUROC 0.8."
    heads = [(s["heading"], s["level"]) for s in d["sections"]]
    assert heads == [("Introduction", 1), ("Methods", 1), ("Cohort", 2)]
    blob = json.dumps(d)
    assert "TABLE TEXT" not in blob and "FIGURE TEXT" not in blob and "GRAPHICAL" not in blob
    assert "as shown in figure 1." in d["sections"][0]["text"]
    assert d["references"] == ["Singer M. Sepsis-3. JAMA 2016."]
    assert d["keywords"] == ["sepsis"]


def test_title_rule():
    reviews = ["Machine learning in ICU: a systematic review", "AI for triage: a scoping review and meta-analysis",
               "Large language models in medicine: a review", "A narrative review of digital twins",
               "Wearables for AF detection: a comprehensive review"]
    research = ["Retrospective review of sepsis alerts at three hospitals",
                "Chart review of discharge notes reveals documentation gaps",
                "Peer review of AI-generated summaries by clinicians: a randomized study",
                "Reviewing radiology reports with LLMs"]
    assert all(TITLE_DENY.search(t) for t in reviews)
    assert not any(TITLE_DENY.search(t) for t in research)


def test_prefilter_fallback_allows_missing_pmcid():
    v = {"name": "L", "year_rule": "pub_year", "route": "pmc", "fallback": "elsevier"}
    m = {"pub_year": 2025, "pmcid": None, "doi": "10.1016/x", "title": "T", "abstract_epmc": "a", "pub_types": []}
    assert prefilter(m, v, (2024, 2026))[0]
    assert prefilter({**m, "doi": None}, v, (2024, 2026))[1] == "no_pmcid"


class FakeResp:
    def __init__(self, status, body=b"<html>Just a moment...</html>", ctype="text/html"):
        self.status_code, self.content, self.headers, self.url = status, body, {"Content-Type": ctype}, "u"
        self.ok = status < 400


def test_host_block_limit(monkeypatch):
    http = Http("t@x.org", {"default": 0})
    calls = []
    monkeypatch.setattr(http, "get", lambda url, **kw: calls.append(url) or FakeResp(403))
    for i in range(6):
        content, _, via = http.fetch_robust(f"https://blocked.example/p{i}")
        assert content is None
    assert len(calls) == Http.HOST_BLOCK_LIMIT        # stopped hitting the host directly
    assert via == "blocked_or_failed(status=host_blocked)"


def test_unlocker_used_when_blocked(monkeypatch):
    monkeypatch.setenv("BRIGHTDATA_API_KEY", "k")
    monkeypatch.setenv("BRIGHTDATA_ZONE", "z")
    http = Http("t@x.org", {"default": 0})
    monkeypatch.setattr(http, "get", lambda url, **kw: FakeResp(403))
    sent = {}

    def post(url, json=None, headers=None, timeout=None):
        sent.update(json=json, auth=headers["Authorization"])
        return FakeResp(200, b"%PDF-1.7 ...", "application/pdf")
    monkeypatch.setattr(http.s, "post", post)
    content, _, via = http.fetch_robust("https://journals.sagepub.com/doi/pdf/10.3233/x")
    assert content.startswith(b"%PDF") and via == "brightdata"
    assert sent["json"] == {"zone": "z", "url": "https://journals.sagepub.com/doi/pdf/10.3233/x", "format": "raw"}
    assert sent["auth"] == "Bearer k" and http.unlocker_calls == 1


def test_elsevier_fallback_and_disabled_venue(cfg, monkeypatch):  # noqa: F811
    cfg["venues"] = {
        "lancet": {"name": "Lancet DH", "query": "L", "year_rule": "pub_year", "route": "pmc", "fallback": "elsevier"},
        "off": {"name": "Off", "query": "O", "year_rule": "pub_year", "route": "pmc", "enabled": False},
    }
    cfg["target_total"] = 4
    recs = [epmc_record(i, "Lancet", 2025, pmcid=(i < 2)) for i in range(4)]
    monkeypatch.setattr(europepmc, "search_all", lambda http, q, desc="": iter(recs if q.startswith("(L") else []))
    monkeypatch.setattr(europepmc, "fulltext_xml", lambda http, pmcid: JATS_RESEARCH)
    monkeypatch.setattr(elsevier, "fetch", lambda http, doi: (ELS_XML, ""))
    ctx = pipeline.Ctx(cfg)
    assert list(ctx.venues) == ["lancet"]
    pipeline.enumerate_candidates(ctx)
    pipeline.fetch(ctx)
    rows = {r["paper_id"]: r["parser"] for r in ctx.state.rows("accepted")}
    assert sorted(rows.values()) == ["elsevier", "elsevier", "jats", "jats"]


def test_elsevier_missing_key(monkeypatch):
    monkeypatch.delenv("ELSEVIER_API_KEY", raising=False)
    assert elsevier.fetch(None, "10.1016/x") == (None, "no_elsevier_api_key")


def test_pdf_source_skipping():
    from mi_corpus import pdf

    class H:
        def __init__(s):
            s.gets = []

        def get_json(s, u, params=None):
            return {"best_oa_location": {"url_for_pdf": f"https://repo.example/{len(s.gets)}.pdf"}}

        def fetch_robust(s, u):
            s.gets.append(u)
            if "repo.example" in u:
                return b"%PDF-1.7", u, "direct"
            return b"<html>not a pdf</html>", u, "direct"

    h = H()
    # first paper found in a repository
    assert pdf.get_pdf(h, "10.1/a", "e")[2] == "direct"
    # make the repository miss from now on: sage/iospress/landing pages return HTML
    h.get_json = lambda u, params=None: None
    for i in range(10):
        assert pdf.get_pdf(h, f"10.1/b{i}", "e")[0] is None
    assert len(h.gets) == 1 + 3 * pdf.MISS_LIMIT  # sagepub, iospress and landing each tried 5 times, then skipped
    calls_before = len(h.gets)
    pdf.get_pdf(h, "10.1/c", "e")
    assert len(h.gets) == calls_before          # every source skipped: no network call


def test_v04_efetch_wrapper_and_oa_filter(cfg, monkeypatch):  # noqa: F811
    from mi_corpus import jats, ncbi
    wrapped = b"<pmc-articleset>" + JATS_RESEARCH.split(b"?>", 1)[1].split(b">", 1)[1] + b"</pmc-articleset>"
    d = jats.parse_jats(wrapped)
    assert d and d["title"] == "Predicting mortality with EHR data" and d["sections"]

    v = {"name": "J", "year_rule": "pub_year", "route": "pmc"}
    m = {"pub_year": 2025, "pmcid": "PMC1", "title": "T", "abstract_epmc": "a", "pub_types": [],
         "is_open_access": False}
    assert prefilter(m, v, (2024, 2026))[1] == "not_open_access"
    assert prefilter({**m, "is_open_access": True}, v, (2024, 2026))[0]

    # NCBI is tried first; Europe PMC is not called when NCBI succeeds
    calls = []
    monkeypatch.setattr(ncbi, "pmc_xml", lambda http, pmcid, email: calls.append("ncbi") or wrapped)
    monkeypatch.setattr(europepmc, "fulltext_xml", lambda http, pmcid: calls.append("epmc") or None)
    cfg["venues"] = {"jx": {"name": "J", "query": "JX", "year_rule": "pub_year", "route": "pmc"}}
    cfg["target_total"] = 2
    recs = [epmc_record(i, "J", 2025) for i in range(2)] + [{**epmc_record(9, "J", 2025), "isOpenAccess": "N"}]
    monkeypatch.setattr(europepmc, "search_all", lambda http, q, desc="": iter(recs))
    ctx = pipeline.Ctx(cfg)
    pipeline.enumerate_candidates(ctx)
    assert ctx.state.count("jx", eligible=1) == 2
    pipeline.fetch(ctx)
    assert calls == ["ncbi", "ncbi"]
    assert {r["via"] for r in ctx.state.rows("accepted")} == {"ncbi_efetch"}


def test_v04_elsevier_refusal_remembered(monkeypatch):
    monkeypatch.setenv("ELSEVIER_API_KEY", "k")
    n = []

    class H:
        def get(self, url, **kw):
            n.append(url)
            return FakeResp(403)
    assert elsevier.fetch(H(), "10.1/a") == (None, "elsevier_unauthorized_403")
    assert elsevier.fetch(H(), "10.1/b") == (None, "elsevier_unauthorized_403")
    assert len(n) == 1
