"""Offline tests: parsing, filters, sampling and an end-to-end run with faked network calls."""

import json

import pytest

from mi_corpus import europepmc, jats, pdf, pipeline
from mi_corpus.filters import page_count, postfilter, prefilter

LOREM = ("Clinical prediction models were trained on electronic health records from three hospitals "
         "and evaluated with temporal validation across sites and years. ") * 12

JATS_RESEARCH = f"""<?xml version="1.0"?>
<!DOCTYPE article PUBLIC "-//NLM//DTD JATS" "JATS-archivearticle1.dtd">
<article xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:mml="http://www.w3.org/1998/Math/MathML" article-type="research-article">
<front><article-meta>
 <article-categories><subj-group subj-group-type="heading"><subject>Articles</subject></subj-group>
   <subj-group><subject>Health policy</subject></subj-group></article-categories>
 <title-group><article-title>Predicting <italic>mortality</italic> with EHR data</article-title></title-group>
 <permissions><license xlink:href="https://creativecommons.org/licenses/by/4.0/"><license-p>CC BY</license-p></license></permissions>
 <abstract><sec><title>Background</title><p>Background text.</p></sec><sec><title>Findings</title><p>We found things.</p></sec></abstract>
 <abstract abstract-type="graphical"><p>GRAPHICAL ABSTRACT TEXT</p></abstract>
 <kwd-group><kwd>mortality</kwd><kwd>EHR</kwd></kwd-group>
</article-meta></front>
<body>
 <boxed-text><caption><title>Research in context</title></caption><sec><title>Evidence before this study</title><p>Prior work.</p></sec></boxed-text>
 <sec><title>Introduction</title><p>{LOREM} See <xref ref-type="fig" rid="f1">figure 1</xref> for details.</p>
   <fig id="f1"><label>Figure 1</label><caption><p>FIGURE CAPTION SHOULD NOT APPEAR</p></caption></fig>
   <p>After the figure the text continues.</p></sec>
 <sec><title>Methods</title><p>{LOREM}</p>
   <sec><title>Statistical analysis</title><p>We used <inline-formula><tex-math>x</tex-math></inline-formula> models.</p>
   <disp-formula>DISPLAY FORMULA</disp-formula>
   <table-wrap><table><tr><td>TABLE CELL SHOULD NOT APPEAR</td></tr></table></table-wrap>
   <list><list-item><p>first item</p></list-item><list-item><p>second item</p></list-item></list></sec></sec>
 <sec><title>Results</title><p>{LOREM}</p></sec>
</body>
<back><ref-list><ref><mixed-citation>Smith J. A paper. Nature. 2020;1:1-2.</mixed-citation></ref>
 <ref><element-citation><person-group><name><surname>Doe</surname></name></person-group><article-title>Another</article-title></element-citation></ref></ref-list>
 <ack><p>ACKNOWLEDGEMENT TEXT</p></ack></back>
</article>""".encode()

JATS_REVIEW = JATS_RESEARCH.replace(b'article-type="research-article"', b'article-type="review-article"')
JATS_COMMENT = JATS_RESEARCH.replace(b"<subject>Articles</subject>", b"<subject>Comment</subject>")


def make_pdf():
    import pymupdf
    doc = pymupdf.open()
    page = doc.new_page()
    y = 72
    for line in ["A FHIR-based registry for rare diseases", "Abstract. We built a registry and evaluated it.",
                 "Keywords. FHIR, registry", "1. Introduction"] + \
                [(LOREM * 2)[i:i + 90] for i in range(0, len(LOREM) * 2, 90)] + \
                ["References", "[1] Doe J. Something. Stud Health Technol Inform. 2024."]:
        page.insert_text((72, y), line, fontsize=9)
        y += 14
        if y > 780:
            page = doc.new_page()
            y = 72
    return doc.tobytes()


# ------------------------------------------------------------------ unit tests

def test_parse_jats_research():
    d = jats.parse_jats(JATS_RESEARCH)
    assert d["article_type"] == "research-article"
    assert d["subjects"] == ["Articles"]                      # topic subj-group ignored
    assert d["title"] == "Predicting mortality with EHR data"
    assert "Background: Background text." in d["abstract"] and "GRAPHICAL" not in d["abstract"]
    text = "\n".join(s["heading"] + " " + s["text"] for s in d["sections"])
    for banned in ("FIGURE CAPTION", "TABLE CELL", "DISPLAY FORMULA", "ACKNOWLEDGEMENT"):
        assert banned not in text
    assert "After the figure the text continues." in text
    assert "See figure 1 for details." in text               # tail text kept after removing <fig>
    assert "- first item" in text and "Prior work." in text
    heads = [s["heading"] for s in d["sections"]]
    assert heads[:3] == ["Research in context", "Evidence before this study", "Introduction"]
    assert d["sections"][0]["text"] == ""                     # caption not repeated as body text
    assert "Statistical analysis" in heads
    assert len(d["references"]) == 2 and d["license_url"].endswith("by/4.0/")


def test_postfilter():
    ok = jats.parse_jats(JATS_RESEARCH)
    ok["n_words"] = 1000
    assert postfilter(ok, 800)[0]
    rev = jats.parse_jats(JATS_REVIEW)
    rev["n_words"] = 1000
    assert postfilter(rev, 800) == (False, "article_type:review-article")
    com = jats.parse_jats(JATS_COMMENT)
    com["n_words"] = 1000
    assert not postfilter(com, 800)[0]
    ok["n_words"] = 100
    assert not postfilter(ok, 800)[0]


def test_page_count():
    assert page_count("123-127") == 5
    assert page_count("1234-8") == 5
    assert page_count("e123") == 1
    assert page_count("vii-viii") is None


def test_prefilter_rules():
    shti = {"name": "MIE", "year_rule": "volume_map", "volumes": {316: 2024}, "route": "pdf", "min_pages": 4}
    base = {"volume": "316", "pages": "100-104", "doi": "10.3233/shti240001", "title": "A study",
            "abstract_epmc": "x", "pub_types": ["Journal Article"]}
    assert prefilter(base, shti, (2024, 2026))[0]
    assert prefilter({**base, "pages": "100-101"}, shti, (2024, 2026))[1] == "short_2_pages"
    assert prefilter({**base, "volume": "310"}, shti, (2024, 2026))[1] == "wrong_volume_or_no_year"
    assert prefilter({**base, "title": "A scoping review of X"}, shti, (2024, 2026))[1] == "title_says_review"
    jr = {"name": "J", "year_rule": "pub_year", "route": "pmc"}
    m = {"pub_year": 2025, "pmcid": "PMC1", "title": "T", "abstract_epmc": "x", "pub_types": ["Review"]}
    assert prefilter(m, jr, (2024, 2026))[1] == "pubtype:review"
    assert prefilter({**m, "pub_types": [], "pmcid": None}, jr, (2024, 2026))[1] == "no_pmcid"
    assert prefilter({**m, "pub_types": [], "pub_year": 2023}, jr, (2024, 2026))[1] == "out_of_year_range"


def test_pymupdf_fallback():
    d = pdf.parse_pdf_pymupdf(make_pdf())
    assert d and "registry" in d["abstract"]
    assert "Clinical prediction models" in d["sections"][0]["text"]
    assert d["references"] and "Doe J" in d["references"][0]


def test_grobid_tei_parse():
    tei = b"""<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader><fileDesc><titleStmt><title>T</title></titleStmt></fileDesc>
    <profileDesc><abstract><div><p>Abs.</p></div></abstract></profileDesc></teiHeader>
    <text><body><div><head n="1">Introduction</head><p>Intro text.</p></div>
    <figure><head>Fig</head><figDesc>NO</figDesc></figure>
    <div><head n="2.1">Data</head><p>Data text.</p><formula>NO</formula></div></body>
    <back><div><listBibl><biblStruct><note type="raw_reference">Ref one.</note></biblStruct></listBibl></div></back></text></TEI>"""
    d = pdf.parse_grobid_tei(tei)
    assert d["title"] == "T" and d["abstract"] == "Abs."
    assert [(s["heading"], s["level"]) for s in d["sections"]] == [("Introduction", 1), ("Data", 2)]
    assert "NO" not in json.dumps(d["sections"]) and d["references"] == ["Ref one."]


# ------------------------------------------------------------------ end to end

def epmc_record(i, journal, year, pmcid=True, volume=None, pages=None, pubtype="Journal Article", title=None):
    return {"id": str(1000 + i), "pmid": str(1000 + i), "pmcid": f"PMC{9000 + i}" if pmcid else None,
            "doi": f"10.1/{journal.lower().replace(' ', '')}.{i}", "title": title or f"Study {i}",
            "pubYear": str(year), "pageInfo": pages,
            "journalInfo": {"volume": volume or "1", "journal": {"title": journal}},
            "abstractText": "<h4>Background</h4>Some abstract.", "pubTypeList": {"pubType": [pubtype]},
            "authorList": {"author": [{"fullName": "Doe J"}]}, "isOpenAccess": "Y", "inEPMC": "Y",
            "citedByCount": 3, "license": "cc by"}


@pytest.fixture
def cfg(tmp_path):
    return {
        "contact_email": "t@example.org", "years": [2024, 2026], "target_total": 7, "seed": 1, "min_words": 300,
        "max_failures_before_drop": 3,
        "paths": {"work_dir": str(tmp_path / "work"), "dataset_dir": str(tmp_path / "dataset")},
        "grobid": {"url": "http://localhost:1"}, "rate_limits": {"default": 0},
        "venues": {
            "jx": {"name": "Journal X", "query": "JX", "year_rule": "pub_year", "route": "pmc"},
            "mie": {"name": "MIE", "query": "SHTI", "year_rule": "volume_map", "volumes": {316: 2024},
                    "route": "pdf", "min_pages": 4},
            "broken": {"name": "Broken", "query": "BR", "year_rule": "pub_year", "route": "pmc"},
        },
    }


def test_end_to_end(cfg, monkeypatch):
    recs = {
        "JX": [epmc_record(i, "Journal X", 2024 + i % 3) for i in range(8)]
              + [epmc_record(50, "Journal X", 2025, pubtype="Review"),
                 epmc_record(51, "Journal X", 2022)],
        "SHTI": [epmc_record(100 + i, "Stud Health", 2024, pmcid=False, volume="316", pages=f"{10*i}-{10*i+4}")
                 for i in range(5)]
                + [epmc_record(120, "Stud Health", 2024, pmcid=False, volume="999", pages="1-5"),
                   epmc_record(121, "Stud Health", 2024, pmcid=False, volume="316", pages="1-2")],
        "BR": [epmc_record(200 + i, "Broken", 2025) for i in range(10)],
    }
    monkeypatch.setattr(europepmc, "search_all", lambda http, q, desc="": iter(recs[q.split(")")[0][1:]]))

    def fake_xml(http, pmcid):
        n = int(pmcid[3:]) - 9000
        if n >= 200:
            return None                       # venue whose full text never resolves -> dropped
        return JATS_REVIEW if n == 3 else JATS_RESEARCH  # one hidden review gets rejected after fetch
    monkeypatch.setattr(europepmc, "fulltext_xml", fake_xml)
    monkeypatch.setattr(pdf, "get_pdf", lambda http, doi, email: (make_pdf(), f"https://x/{doi}.pdf", "direct"))
    monkeypatch.setattr(pdf, "grobid_alive", lambda http, base: False)

    ctx = pipeline.Ctx(cfg)
    pipeline.enumerate_candidates(ctx)
    assert ctx.state.count("jx", eligible=1) == 8
    assert ctx.state.count("mie") == 6            # volume 999 never stored
    assert ctx.state.count("mie", eligible=1) == 5

    pipeline.fetch(ctx)
    acc = {v: ctx.state.count(v, "accepted") for v in cfg["venues"]}
    assert acc["broken"] == 0 and sum(acc.values()) == 7
    assert acc["mie"] == 5 or acc["jx"] >= 3      # water-filling after the broken venue drops
    assert ctx.state.count("jx", "rejected") <= 1

    # resumable: a second fetch with a larger target continues, never re-fetching accepted papers
    pipeline.fetch(ctx, target=12)
    assert ctx.state.count(status="accepted") == 12  # 7 jx research + 5 mie
    pipeline.export(ctx)
    out = ctx.out
    lines = (out / "papers.jsonl").read_text().splitlines()
    assert len(lines) == 12
    rec = json.loads(lines[0])
    assert rec["full_text"].startswith("## Abstract") and rec["n_words"] > 300
    assert "TABLE CELL" not in rec["full_text"]
    assert (out / "metadata.csv").read_text().count("\n") == 13
    assert len(list((out / "text").rglob("*.md"))) == 12
    assert "| mie |" in (out / "README.md").read_text()
