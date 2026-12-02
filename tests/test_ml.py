"""The ML venues phase (v2.0): dblp listing, PDF address rewrites, recent-first ranking, appendix cut,
track exclusion, page limit, per-config local files and the parallel fetch. All offline."""

from collections import Counter
from pathlib import Path

import pytest

from conftest import with_venues
from data import LOREM, make_pdf
from paper_corpus.config import load_config
from paper_corpus.core import pipeline
from paper_corpus.core.context import Ctx
from paper_corpus.core.records import empty_meta
from paper_corpus.core.rules import effective_rules, prefilter
from paper_corpus.fulltext import open_pdf
from paper_corpus.parsers import first_pages
from paper_corpus.sources import REGISTRY, SearchIncomplete, dblp

ROOT = Path(__file__).resolve().parents[1]


def dblp_hit(i, year=2024, venue="NeurIPS", ee=None, **extra):
    return {"info": {"key": f"conf/nips/Paper{year}_{i}", "title": f"Learning thing {i}.", "year": str(year),
                     "authors": {"author": [{"text": "Wei Wang 0001"}, {"text": "Ada Lovelace"}]},
                     "venue": venue, "type": "Conference and Workshop Papers", "access": "open",
                     "ee": ee or f"https://proceedings.neurips.cc/paper_files/paper/{year}/hash/h{i}-Abstract-Conference.html",
                     **extra}}


class PagedHttp:
    """Fake dblp API: serves `hits` in pages of `page`; `fail_at` offset gives no answer."""

    def __init__(self, hits, page=1000, fail_at=None, total=None):
        self.hits, self.page, self.fail_at, self.total, self.calls = hits, page, fail_at, total, []

    def get(self, url, params=None, timeout=None):
        f = params["f"]
        self.calls.append((params["q"], f))
        if f == self.fail_at:
            return None
        part = self.hits[f:f + self.page]
        data = {"result": {"hits": {"@total": str(self.total if self.total is not None else len(self.hits)),
                                    "hit": part}}}
        return type("R", (), {"status_code": 200, "content": b"{}", "json": lambda self: data})()


# ---------------------------------------------------------------------------------------------- dblp

def test_dblp_normalize():
    info = dblp_hit(1, ee=["https://doi.org/10.1609/aaai.v38i1.1", "https://ojs.aaai.org/index.php/AAAI/article/view/1"],
                    doi="10.1609/AAAI.V38I1.1", pages="10-18")["info"]
    m = dblp.normalize(info, "AAAI")
    assert m["title"] == "Learning thing 1"                      # dblp's trailing period removed
    assert m["authors"] == ["Wei Wang", "Ada Lovelace"]          # disambiguation number removed
    assert m["doi"] == "10.1609/aaai.v38i1.1" and m["pub_year"] == 2024 and m["pages"] == "10-18"
    assert m["landing_url"] == "https://ojs.aaai.org/index.php/AAAI/article/view/1"   # the non-doi.org link wins
    assert m["source_id"] == "conf/nips/Paper2024_1"


def test_dblp_pagination_and_completeness():
    hits = [dblp_hit(i) for i in range(2500)]
    h = PagedHttp(hits)
    got = dblp.search_toc(h, "db/conf/nips/neurips2024.bht")
    assert len(got) == 2500 and [c[1] for c in h.calls] == [0, 1000, 2000]
    assert h.calls[0][0] == "toc:db/conf/nips/neurips2024.bht:"
    with pytest.raises(SearchIncomplete):
        dblp.search_toc(PagedHttp(hits, fail_at=1000), "x")
    with pytest.raises(SearchIncomplete):
        dblp.search_toc(PagedHttp(hits[:900], total=950), "x")
    assert dblp.search_toc(PagedHttp([]), "missing") == []      # a key that does not exist: no papers, no error


def test_dblp_search_skips_front_matter_and_dedupes(monkeypatch):
    def fake_toc(http, toc, desc=""):
        year = int(toc[-8:-4])
        out = [dblp_hit(i, year)["info"] for i in range(3)]
        out.append({"key": f"conf/nips/{year}", "title": f"Proceedings of NeurIPS {year}", "type": "Editorship"})
        out.append({"key": "fm", "title": "Front Matter", "year": str(year)})
        return out + [dblp_hit(0, year)["info"]]                  # duplicate key
    monkeypatch.setattr(dblp, "search_toc", fake_toc)
    venue = {"name": "NeurIPS", "listing": {"source": "dblp", "toc": ["db/conf/nips/neurips{year}.bht"]}}
    from types import SimpleNamespace
    metas = list(REGISTRY["dblp"].search(SimpleNamespace(http=None, cfg={}), "neurips", venue, (2024, 2025)))
    assert len(metas) == 6 and {m["pub_year"] for m in metas} == {2024, 2025}


DUMP = """<?xml version="1.0" encoding="ISO-8859-1"?>
<!DOCTYPE dblp SYSTEM "dblp.dtd">
<dblp>
<proceedings mdate="2024-07-01" key="conf/icml/2024">
<editor>Someone</editor>
<title>Proceedings of ICML 2024</title>
<year>2024</year>
<url>db/conf/icml/icml2024.html</url>
</proceedings>
<inproceedings mdate="2024-08-01" key="conf/icml/AbbasG24">
<author orcid="0000-0001">J&uuml;rgen M&uuml;ller 0002</author>
<author>Ada Lovelace</author>
<title>Learning <i>fast</i> things with &alpha;-divergence.</title>
<pages>1-20</pages>
<year>2024</year>
<booktitle>ICML</booktitle>
<ee type="oa">https://proceedings.mlr.press/v235/abbas24a.html</ee>
<crossref>conf/icml/2024</crossref>
<url>db/conf/icml/icml2024.html#AbbasG24</url>
</inproceedings>
<inproceedings mdate="2024-08-01" key="conf/icml/Old18"><author>A B</author><title>Too old.</title><year>2018</year><url>db/conf/icml/icml2018.html#Old18</url></inproceedings>
<inproceedings mdate="2024-08-01" key="conf/kdd/Z25">
<author>Z Z</author>
<title>Mining data</title>
<year>2025</year>
<ee>https://doi.org/10.1145/3690624.3709001</ee>
<url>db/conf/kdd/kdd2025-1.html#Z25</url>
</inproceedings>
<article mdate="2024-08-01" key="journals/jmlr/X24">
<author>Not wanted</author><title>Journal paper</title><year>2024</year><url>db/journals/jmlr/jmlr25.html#X24</url>
</article>
</dblp>
"""


def test_dblp_dump(cfg, tmp_path, monkeypatch):
    import gzip
    dump = tmp_path / "dblp.xml.gz"
    with gzip.open(dump, "wt", encoding="latin-1") as f:
        f.write(DUMP)
    cfg = with_venues(cfg, {
        "icml": {"name": "ICML", "listing": {"source": "dblp", "toc": ["db/conf/icml/icml{year}.bht"]},
                 "fulltext": ["open_pdf"], "year_rule": "pub_year"},
        "kdd": {"name": "KDD", "listing": {"source": "dblp", "toc": ["db/conf/kdd/kdd{year}.bht",
                                                                   "db/conf/kdd/kdd{year}-1.bht"]},
                "fulltext": ["open_pdf"], "year_rule": "pub_year"}},
        dblp_dump=str(dump), rules={"require_abstract": False})
    monkeypatch.setattr(dblp, "search_toc", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no API")))
    ctx = Ctx(cfg)
    m = list(REGISTRY["dblp"].search(ctx, "icml", ctx.venues["icml"], ctx.years))
    assert len(m) == 1                                                  # proceedings and the 2018 paper skipped
    assert m[0]["title"] == "Learning fast things with \u03b1-divergence"
    assert m[0]["authors"] == ["J\u00fcrgen M\u00fcller", "Ada Lovelace"]
    assert m[0]["landing_url"] == "https://proceedings.mlr.press/v235/abbas24a.html" and m[0]["is_open_access"]
    k = list(REGISTRY["dblp"].search(ctx, "kdd", ctx.venues["kdd"], ctx.years))
    assert k[0]["doi"] == "10.1145/3690624.3709001" and k[0]["pub_year"] == 2025
    assert (ctx.work / "cache" / "dblp_dump_index.json").exists()
    dump.write_bytes(b"")                                               # rewritten with the same size: cache reused
    ctx2 = Ctx(cfg)
    with gzip.open(dump, "wt", encoding="latin-1") as f:
        f.write(DUMP)
    monkeypatch.setattr(dblp, "scan_dump", lambda *a, **k: (_ for _ in ()).throw(AssertionError("cache not used")))
    assert len(list(REGISTRY["dblp"].search(ctx2, "icml", ctx2.venues["icml"], ctx2.years))) == 1
    pipeline.enumerate_candidates(ctx2)
    assert ctx2.state.count("kdd", eligible=1) == 1


def test_dblp_dump_records_sharing_a_line(tmp_path):
    """The real dblp.xml ends one record and starts the next on the same line; none may be lost."""
    rec = ('<inproceedings mdate="2024-01-01" key="conf/{v}/P{i}">\n<author>A B</author>\n<title>T {i}.</title>\n'
           '<year>2024</year>\n<url>db/conf/{v}/{v}2024.html#P{i}</url>\n</inproceedings>')
    venues = ["nips", "nips", "other", "nips", "other", "other", "nips", "nips"]
    body = "".join(rec.format(v=v, i=i) for i, v in enumerate(venues))      # all glued: "</x><y ...>"
    body += '<inproceedings mdate="x" key="conf/nips/One"><title>One line.</title><year>2024</year>' \
            '<url>db/conf/nips/nips2024.html#One</url></inproceedings>\n'
    path = tmp_path / "d.xml"
    path.write_text("<dblp>\n" + body + "\n</dblp>\n")
    idx = dblp.scan_dump(path, ["conf/nips/"], [2020, 2026])
    assert len(idx["db/conf/nips/nips2024.html"]) == 6


def test_dblp_bot_check_is_explained():
    class R:
        status_code, content = 200, b"<html><title>Making sure you&#39;re not a bot!</title>anubis_challenge"

        def json(self):
            raise ValueError

    class H:
        def get(self, *a, **k):
            return R()
    with pytest.raises(SearchIncomplete, match="dblp_dump"):
        dblp.search_toc(H(), "db/conf/icml/icml2024.bht")


def test_dblp_config_check():
    with pytest.raises(ValueError, match="toc"):
        REGISTRY["dblp"].check_config("x", {"source": "dblp", "toc": ["db/conf/icml/icml2024.bht"]})


# ---------------------------------------------------------------------------------------------- config

def test_ml_config_loads_and_ignores_medical_local(tmp_path):
    for name in ("config_ml.yaml", "config.yaml"):
        (tmp_path / name).write_text((ROOT / name).read_text())
    (tmp_path / "local.yaml").write_text(
        "contact_email: me@bgu.ac.il\npaths: {work_dir: /old/work}\ngrobid: {workers: 2}\n")
    ml = load_config(tmp_path / "config_ml.yaml")
    assert ml["contact_email"] == "me@bgu.ac.il" and ml["grobid"]["workers"] == 2
    assert ml["paths"]["work_dir"] == "./work_ml"                 # the medical path did not leak in
    assert load_config(tmp_path / "config.yaml")["paths"]["work_dir"] == "/old/work"
    (tmp_path / "local_ml.yaml").write_text("target_total: 50\n")
    assert load_config(tmp_path / "config_ml.yaml")["target_total"] == 50
    assert set(ml["venues"]) == {"neurips", "icml", "iclr", "uai", "chil", "ml4h", "aaai", "kdd", "icdm", "ijcai"}
    assert all(v["listing"]["source"] == "dblp" and v["main_text_only"] for v in ml["venues"].values())


def test_ml_rules():
    ml = load_config(ROOT / "config_ml.yaml")
    venue = ml["venues"]["neurips"]
    rules = effective_rules(ml, venue)
    fetchers = [open_pdf.OpenPDF()]

    def check(**kw):
        meta = empty_meta(pub_year=2024, landing_url="https://proceedings.neurips.cc/x/hash/a-Abstract-Conference.html",
                          title="Deep sets")
        meta.update(kw)
        return prefilter(meta, venue, ml["years"], rules, fetchers)[:2]
    assert check() == (True, "")                                  # no abstract needed: dblp has none
    assert check(title="A Survey on Graph Learning")[1] == "title_says_review"
    assert check(title="Position: Benchmarks are broken")[1] == "title_says_review"
    assert check(landing_url="https://proceedings.neurips.cc/x/hash/a-Abstract-Datasets_and_Benchmarks_Track.html")[1] \
        == "excluded_track"
    aaai = ml["venues"]["aaai"]
    meta = empty_meta(pub_year=2025, pages="23-24", title="Student abstract thing", doi="10.1609/aaai.v39i1.1")
    assert prefilter(meta, aaai, ml["years"], effective_rules(ml, aaai), fetchers)[1] == "short_2_pages"


# ---------------------------------------------------------------------------------------------- PDF addresses

class NoNetwork:
    def get_json(self, *a, **k):
        raise AssertionError("no network expected")


def first_url(venue_key, landing, doi=None):
    ml = load_config(ROOT / "config_ml.yaml")
    ctx = type("C", (), {"cfg": ml})()
    s = open_pdf.settings_for(ctx, ml["venues"][venue_key])
    return next(open_pdf.candidate_pdf_urls(NoNetwork(), {"landing_url": landing, "doi": doi}, "e", s, {}))


def test_pdf_rewrites_per_venue():
    assert first_url("neurips", "https://proceedings.neurips.cc/paper_files/paper/2024/hash/abc-Abstract-Conference.html") \
        == "https://proceedings.neurips.cc/paper_files/paper/2024/file/abc-Paper-Conference.pdf"
    assert first_url("neurips", "https://proceedings.neurips.cc/paper/2020/hash/abc-Abstract.html") \
        == "https://proceedings.neurips.cc/paper/2020/file/abc-Paper.pdf"
    assert first_url("iclr", "https://proceedings.iclr.cc/paper_files/paper/2026/hash/ab12-Abstract-Conference.html") \
        == "https://proceedings.iclr.cc/paper_files/paper/2026/file/ab12-Paper-Conference.pdf"
    ml = load_config(ROOT / "config_ml.yaml")
    s = open_pdf.settings_for(type("C", (), {"cfg": ml})(), ml["venues"]["iclr"])

    class Page:
        def fetch_robust(self, url):
            raise AssertionError("OpenReview asks programs for a browser check: it must not be contacted")
    urls = list(open_pdf.candidate_pdf_urls(Page(), {"landing_url": "https://openreview.net/forum?id=Xy-Z_1"},
                                            "e", s, {}))
    assert urls == []                                             # -> the arxiv step takes over


def test_pmlr_uses_the_paper_page():
    """PMLR keeps newer PDFs on GitHub and older ones on its own site; the paper page links the right one."""
    ml = load_config(ROOT / "config_ml.yaml")
    s = open_pdf.settings_for(type("C", (), {"cfg": ml})(), ml["venues"]["icml"])

    class Page:
        def fetch_robust(self, url):
            html = (b'<meta name="citation_pdf_url" '
                    b'content="https://raw.githubusercontent.com/mlresearch/v235/main/assets/liu24p/liu24p.pdf">')
            return html, url, "direct"
    urls = list(open_pdf.candidate_pdf_urls(Page(), {"landing_url": "https://proceedings.mlr.press/v235/liu24p.html"},
                                            "e", s, {}))
    assert urls == ["https://raw.githubusercontent.com/mlresearch/v235/main/assets/liu24p/liu24p.pdf"]


def test_not_found_does_not_skip_a_site():
    """404s on one site must not stop later papers there (this skipped every older PMLR volume once)."""
    calls = []

    class H:
        def get_json(self, *a, **k):
            return None

        def fetch_robust(self, url):
            calls.append(url)
            if url.endswith("ok.pdf"):
                return b"%PDF-1.7", url, "direct"
            return None, url, "blocked_or_failed(status=404)"
    s = {"patterns": ["https://site.example/{source_id}"], "use_landing_page": False, "use_unpaywall": False}
    misses = {}
    for i in range(open_pdf.MISS_LIMIT + 3):
        open_pdf.get_pdf(H(), {"source_id": f"p{i}.pdf"}, "e", s, misses)
    got = open_pdf.get_pdf(H(), {"source_id": "ok.pdf"}, "e", s, misses)
    assert got[0] == b"%PDF-1.7"
    misses = {}
    H.fetch_robust = lambda self, url: (None, url, "blocked_or_failed(status=403)")
    for i in range(open_pdf.MISS_LIMIT):
        open_pdf.get_pdf(H(), {"source_id": f"q{i}.pdf"}, "e", s, misses)
    assert open_pdf.get_pdf(H(), {"source_id": "x.pdf"}, "e", s, misses)[2] == "source_skipped"


def test_blocked_publishers_are_never_asked():
    ml = load_config(ROOT / "config_ml.yaml")
    ctx = type("C", (), {"cfg": ml})()

    class H:
        def get_json(self, url, params=None):
            return {"oa_locations": [{"url_for_pdf": "https://www.ijcai.org/proceedings/2024/0001.pdf"},
                                     {"url_for_pdf": "https://arxiv.org/pdf/2401.00001"}]}

        def fetch_robust(self, *a, **k):
            raise AssertionError("the IJCAI page (or its doi.org link) must not be opened")
    s = open_pdf.settings_for(ctx, ml["venues"]["ijcai"])
    urls = list(open_pdf.candidate_pdf_urls(H(), {"doi": "10.24963/ijcai.2024/1",
                                                  "landing_url": "https://www.ijcai.org/proceedings/2024/1"}, "e", s, {}))
    assert urls == ["https://export.arxiv.org/pdf/2401.00001"]    # arXiv author copy, via arXiv's robot address
    s["use_landing_page"] = True                                  # even with landing pages on, no doi.org detour
    assert list(open_pdf.candidate_pdf_urls(H(), {"doi": "10.24963/ijcai.2024/1",
                                                  "landing_url": "https://www.ijcai.org/proceedings/2024/1"}, "e", s, {})) \
        == ["https://export.arxiv.org/pdf/2401.00001"]


# ---------------------------------------------------------------------------------------------- ranking

def test_year_weights_put_recent_years_first(cfg):
    cfg = with_venues(cfg, {"v": {"name": "V", "listing": {"source": "europepmc", "query": "V"},
                                  "fulltext": ["open_pdf"], "year_rule": "pub_year"}},
                      year_weights={2026: 3, 2025: 3, 2024: 3, 2023: 1, 2022: 1, 2021: 0.5, 2020: 0.5})
    ctx = Ctx(cfg)
    by_year = {y: [f"p{y}_{i}" for i in range(400)] for y in range(2020, 2027)}
    ranks = pipeline._weighted_order(by_year, cfg["year_weights"], 1)
    first = sorted(ranks, key=ranks.get)[:1200]
    share = sum(p[1:5] in ("2024", "2025", "2026") for p in first) / len(first)
    assert 0.72 <= share <= 0.78
    assert len(ranks) == 2800 and sorted(ranks.values()) == list(range(2800))   # every paper ranked once
    small = pipeline._weighted_order({2026: ["a"], 2020: [f"b{i}" for i in range(5)]}, {2026: 3, 2020: 0.5}, 1)
    assert sorted(small, key=small.get)[0] == "a" and len(small) == 6           # small years run out gracefully
    ctx.close() if hasattr(ctx, "close") else None


# ---------------------------------------------------------------------------------------------- main text only

def sec(h, n=None, text="words " * 50):
    s = {"heading": h, "level": 1, "text": text}
    if n:
        s["number"] = n
    return s


def test_cut_appendix():
    body = [sec("Introduction", "1"), sec("Method", "2"), sec("Experiments", "3"), sec("Conclusion", "4")]
    kept, n = pipeline.cut_appendix(body + [sec("Proofs", "A"), sec("More results", "B.1")])
    assert [s["heading"] for s in kept] == ["Introduction", "Method", "Experiments", "Conclusion"] and n == 2
    kept, n = pipeline.cut_appendix(body + [sec("NeurIPS Paper Checklist"), sec("Answer: [Yes]")])
    assert len(kept) == 4 and n == 2
    kept, n = pipeline.cut_appendix(body + [sec("Appendix")])
    assert n == 1
    kept, n = pipeline.cut_appendix([sec("Abstract"), sec("Appendix of related work"), sec("Method")])
    assert n == 0                                                    # never cuts the first two sections
    assert pipeline.cut_appendix(body) == (body, 0)


def test_first_pages():
    import pymupdf
    d = pymupdf.open()
    for _ in range(20):
        d.new_page()
    pdf = d.tobytes()
    assert len(pymupdf.open(stream=first_pages(pdf, 15), filetype="pdf")) == 15
    assert first_pages(pdf, None) is pdf and first_pages(pdf, 30) is pdf
    assert first_pages(b"not a pdf", 3) == b"not a pdf"


# ---------------------------------------------------------------------------------------------- end to end

def ml_cfg(cfg, **extra):
    return with_venues(cfg, {
        "neurips": {"name": "NeurIPS", "listing": {"source": "dblp", "toc": ["db/conf/nips/neurips{year}.bht"]},
                    "fulltext": ["open_pdf"], "year_rule": "pub_year", "main_text_only": True, "max_pdf_pages": 15,
                    "pdf_url_rewrites": [["/hash/", "/file/"], ["-Abstract-Conference.html", "-Paper-Conference.pdf"]]},
        "chil": {"name": "CHIL", "listing": {"source": "dblp", "toc": ["db/conf/chil/chil{year}.bht"]},
                 "fulltext": ["open_pdf"], "year_rule": "pub_year", "main_text_only": True}},
        rules={"require_abstract": False, "exclude_url_pattern": "Datasets_and_Benchmarks"},
        min_words=300, **extra)


def fake_dblp(monkeypatch):
    def fake_toc(http, toc, desc=""):
        year = int(toc[-8:-4])
        n = 30 if "nips" in toc else 2
        out = [dblp_hit(i, year)["info"] for i in range(n)]
        for o in out:
            o["key"] = toc.split("/")[2] + o["key"]
        out[0]["ee"] = out[0]["ee"].replace("Conference", "Datasets_and_Benchmarks")
        return out
    monkeypatch.setattr(dblp, "search_toc", fake_toc)


def test_ml_end_to_end_parallel(cfg, monkeypatch):
    fake_dblp(monkeypatch)
    asked = []

    def fake_get_pdf(http, meta, email, s, misses):
        url = (next(open_pdf.candidate_pdf_urls(http, meta, email, s, misses)) if s["rewrites"]
               else meta["landing_url"])
        if s["rewrites"]:
            asked.append(url)
        if meta["title"].endswith(" 7"):
            return None, None, "http_404"
        return make_pdf(), url, "direct"
    monkeypatch.setattr(open_pdf, "get_pdf", fake_get_pdf)
    cfg = ml_cfg(cfg, target_total=20, fetch_workers=3, keep_pdfs=False,
                 year_weights={2026: 3, 2025: 3, 2024: 1})
    ctx = Ctx(cfg)
    pipeline.enumerate_candidates(ctx)
    assert ctx.state.count("neurips") == 90 and ctx.state.count("neurips", eligible=1) == 87   # 3 D&B excluded
    pipeline.fetch(ctx)
    acc = Counter(r["venue"] for r in ctx.state.rows("accepted"))
    assert sum(acc.values()) == 20 and acc["chil"] == 3                       # CHIL runs out (3 eligible), NeurIPS fills up
    assert all("/file/" in u and u.endswith("-Paper-Conference.pdf") for u in asked) and asked
    assert not list((ctx.work / "cache/pdf").glob("*.pdf"))                   # keep_pdfs: false
    years = Counter(r["year"] for r in ctx.state.rows("accepted") if r["venue"] == "neurips")
    assert years[2024] <= 3                                                   # recent years first
    pipeline.fetch(ctx, target=25)                                            # resumable
    assert ctx.state.count(status="accepted") == 25


def test_require_grobid(cfg):
    ctx = Ctx(ml_cfg(cfg, require_grobid=True))
    with pytest.raises(SystemExit, match="GROBID is not running"):
        pipeline.fetch(ctx)


def test_appendix_dropped_and_official_title_kept(cfg, monkeypatch):
    fake_dblp(monkeypatch)
    ctx = Ctx(ml_cfg(cfg))
    pipeline.enumerate_candidates(ctx)
    row = ctx.state.next_pending("neurips")
    import json
    meta = json.loads(row["meta_json"])
    doc = {"title": "LEARNING THING (garbled by GROBID)", "abstract": "We learn things.",
           "sections": [sec("Introduction", "1", LOREM), sec("Method", "2", LOREM), sec("Results", "3", LOREM),
                        sec("Additional proofs", "A", LOREM * 5), sec("NeurIPS Paper Checklist", None, LOREM)],
           "references": ["[1] x"]}
    status, reason, parser, via, out = pipeline.finalize(ctx, row, meta, ctx.venues["neurips"], doc, "grobid", "direct")
    assert status == "accepted"
    assert out["title"] == meta["title"] and out["title_extracted"].startswith("LEARNING")
    assert out["appendix_sections_dropped"] == 2 and "Additional proofs" not in out["full_text"]
    assert ctx.state.next_pending("neurips", exclude=[row["paper_id"]])["paper_id"] != row["paper_id"]


# ---------------------------------------------------------------------------------------------- arXiv fallback

FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
 <entry><id>http://arxiv.org/abs/1909.00001v3</id><title>Deep Sets for
   Everything: A Study</title><author><name>Someone Else</name></author></entry>
 <entry><id>http://arxiv.org/abs/1909.12345v2</id><title>Deep Sets for
   Everything: A Study</title><author><name>J\xc3\xbcrgen M\xc3\xbcller</name></author>
   <author><name>Ada Lovelace</name></author></entry>
</feed>"""


def test_arxiv_matching():
    from paper_corpus.fulltext import arxiv
    entries = arxiv.parse_feed(FEED)
    assert [e["id"] for e in entries] == ["1909.00001", "1909.12345"]
    hit = arxiv.best_match(entries, "Deep sets for everything - a study.", ["Jurgen Muller", "Ada Lovelace"])
    assert hit["id"] == "1909.12345"                    # same title, but the first entry has the wrong authors
    assert arxiv.best_match(entries, "Deep Sets for Nothing at All", ["Jurgen Muller"]) is None
    assert arxiv.best_match(entries, "Deep Sets for Everything: A Study", []) is not None
    assert arxiv.ArXiv().can_try({"title": "Hi"}, {}) == (False, "no_title")


def test_arxiv_fetch_after_open_pdf_misses(cfg, monkeypatch):
    """ICLR 2021 paper: open_pdf has no allowed address (OpenReview blocked), so arXiv delivers."""
    asked = []

    class R:
        ok, status_code, content = True, 200, FEED

    def fake_get(self, url, params=None, **k):
        asked.append((url, params))
        return R()

    def fake_fetch(self, url):
        asked.append((url, None))
        return (make_pdf(), url, "direct") if url == "https://export.arxiv.org/pdf/1909.12345" else (None, url, "x")
    from paper_corpus.core.http import Http
    monkeypatch.setattr(Http, "get", fake_get)
    monkeypatch.setattr(Http, "fetch_robust", fake_fetch)
    cfg = with_venues(cfg, {"iclr": {"name": "ICLR", "listing": {"source": "dblp", "toc": ["x{year}"]},
                                     "fulltext": ["open_pdf", "arxiv"], "year_rule": "pub_year",
                                     "pdf_blocked_hosts": ["openreview.net"]}},
                      rules={"require_abstract": False}, min_words=100)
    ctx = Ctx(cfg)
    meta = empty_meta(title="Deep Sets for Everything: A Study", authors=["Jürgen Müller"], pub_year=2025,
                      source_id="conf/iclr/M21", landing_url="https://openreview.net/forum?id=abc")
    from paper_corpus.fulltext import chain
    got = None
    for f in chain(ctx.venues["iclr"]):
        if f.can_try(meta, ctx.venues["iclr"])[0]:
            got = f.fetch(ctx, meta, ctx.venues["iclr"])
            if not hasattr(got, "reason"):
                break
    assert got.via == "arxiv" and got.url == "https://arxiv.org/abs/1909.12345"
    assert asked[0][1]["search_query"] == 'ti:"deep sets for everything a study"'
    assert not any("openreview" in u for u, _ in asked)
