"""Eligibility rules and configuration loading."""

from pathlib import Path

import pytest

from data import JATS_COMMENT, JATS_RESEARCH, JATS_REVIEW
from paper_corpus import fulltext
from paper_corpus.config import ConfigError, load_config, prepare
from paper_corpus.core.rules import DEFAULT_RULES, page_count, postfilter, prefilter, title_says_review
from paper_corpus.parsers import jats

ROOT = Path(__file__).resolve().parents[1]


def chain(*names):
    return [fulltext.REGISTRY[n] for n in names]


def test_postfilter():
    ok = jats.parse(JATS_RESEARCH)
    ok["n_words"] = 1000
    assert postfilter(ok, 800)[0]
    rev = jats.parse(JATS_REVIEW)
    rev["n_words"] = 1000
    assert postfilter(rev, 800) == (False, "article_type:review-article")
    com = jats.parse(JATS_COMMENT)
    com["n_words"] = 1000
    assert postfilter(com, 800) == (False, "subject:Comment")
    ok["n_words"] = 100
    assert postfilter(ok, 800) == (False, "too_short_100_words")


def test_page_count():
    assert page_count("123-127") == 5
    assert page_count("1234-8") == 5
    assert page_count("e123") == 1
    assert page_count("vii-viii") is None


def test_prefilter_rules():
    shti = {"name": "MIE", "year_rule": "volume_map", "volumes": {316: 2024}, "min_pages": 4}
    base = {"volume": "316", "pages": "100-104", "doi": "10.3233/shti240001", "title": "A study",
            "abstract_epmc": "x", "pub_types": ["Journal Article"]}
    pdf = chain("open_pdf")
    assert prefilter(base, shti, (2024, 2026), None, pdf)[0]
    assert prefilter({**base, "pages": "100-101"}, shti, (2024, 2026), None, pdf)[1] == "short_2_pages"
    assert prefilter({**base, "pages": "iii-v"}, shti, (2024, 2026), None, pdf)[1] == "front_matter"
    assert prefilter({**base, "volume": "310"}, shti, (2024, 2026), None, pdf)[1] == "wrong_volume_or_no_year"
    assert prefilter({**base, "title": "A scoping review of X"}, shti, (2024, 2026), None, pdf)[1] == "title_says_review"
    assert prefilter({**base, "doi": None}, shti, (2024, 2026), None, pdf)[1] == "no_doi"
    jr = {"name": "J", "year_rule": "pub_year"}
    m = {"pub_year": 2025, "pmcid": "PMC1", "title": "T", "abstract_epmc": "x", "pub_types": ["Review"],
         "is_open_access": True}
    p = chain("pmc")
    assert prefilter(m, jr, (2024, 2026), None, p)[1] == "pubtype:review"
    assert prefilter({**m, "pub_types": [], "pmcid": None}, jr, (2024, 2026), None, p)[1] == "no_pmcid"
    assert prefilter({**m, "pub_types": [], "is_open_access": False}, jr, (2024, 2026), None, p)[1] == "not_open_access"
    assert prefilter({**m, "pub_types": [], "pub_year": 2023}, jr, (2024, 2026), None, p)[1] == "out_of_year_range"
    assert prefilter({**m, "pub_types": [], "abstract_epmc": ""}, jr, (2024, 2026), None, p)[1] == "no_abstract"
    # rule order: the year is checked before the publication type
    assert prefilter({**m, "pub_year": 2019}, jr, (2024, 2026), None, p)[1] == "out_of_year_range"


def test_prefilter_fallback_allows_missing_pmcid():
    v = {"name": "L", "year_rule": "pub_year"}
    m = {"pub_year": 2025, "pmcid": None, "doi": "10.1016/x", "title": "T", "abstract_epmc": "a", "pub_types": []}
    assert prefilter(m, v, (2024, 2026), None, chain("pmc", "elsevier"))[0]
    assert prefilter({**m, "doi": None}, v, (2024, 2026), None, chain("pmc", "elsevier"))[1] == "no_pmcid"


def test_venue_rule_override():
    rules = {**DEFAULT_RULES, "require_abstract": False, "exclude_pub_types": []}
    m = {"pub_year": 2025, "doi": "10.1/x", "title": "T", "pub_types": ["Review"]}
    assert prefilter(m, {"year_rule": "pub_year"}, (2024, 2026), rules, chain("open_pdf"))[0]


def test_title_rule():
    reviews = ["Machine learning in ICU: a systematic review", "AI for triage: a scoping review and meta-analysis",
               "Large language models in medicine: a review", "A narrative review of digital twins",
               "Wearables for AF detection: a comprehensive review"]
    research = ["Retrospective review of sepsis alerts at three hospitals",
                "Chart review of discharge notes reveals documentation gaps",
                "Peer review of AI-generated summaries by clinicians: a randomized study",
                "Reviewing radiology reports with LLMs"]
    assert all(title_says_review(t) for t in reviews)
    assert not any(title_says_review(t) for t in research)


def test_shipped_config_reproduces_november_run():
    c = load_config(ROOT / "config.yaml")
    v = c["venues"]
    assert set(v) == {"medinfo", "mie", "jamia", "lancet_dh", "npj_dm", "jamia_open", "jmir_mi", "bmc_midm", "amia"}
    assert v["amia"]["enabled"] is False
    assert v["lancet_dh"]["fulltext"] == ["pmc", "elsevier"]
    assert v["mie"]["volumes"] == {270: 2020, 281: 2021, 294: 2022, 302: 2023, 316: 2024, 327: 2025, 336: 2026}
    assert v["medinfo"]["volumes"] == {290: 2021, 310: 2023, 329: 2025}
    assert v["mie"]["volume_files"] == v["medinfo"]["volume_files"]          # YAML anchor shared
    assert v["mie"]["listing"]["query"] == 'JOURNAL:"Stud Health Technol Inform"'
    assert c["years"] == [2020, 2026] and c["target_total"] == 10000
    # the rules written out in config.yaml are exactly the built-in defaults
    for k, val in DEFAULT_RULES.items():
        assert c["rules"][k] == val, k


def test_old_style_venue_is_upgraded(cfg):
    v = cfg["venues"]
    assert v["jx"]["listing"] == {"source": "europepmc", "query": "JX"} and v["jx"]["fulltext"] == ["pmc"]
    assert v["mie"]["fulltext"] == ["open_pdf"] and "route" not in v["mie"]
    old = prepare({"venues": {"l": {"query": "L", "route": "pmc", "fallback": "elsevier"}}})
    assert old["venues"]["l"]["fulltext"] == ["pmc", "elsevier"]


@pytest.mark.parametrize("venue, msg", [
    ({"fulltext": ["pmc"]}, "needs a listing block"),
    ({"listing": {"source": "nope"}, "fulltext": ["pmc"]}, "unknown listing source 'nope'"),
    ({"listing": {"source": "europepmc"}, "fulltext": ["pmc"]}, "listing.query is required"),
    ({"listing": {"source": "europepmc", "query": "q"}}, "needs a fulltext list"),
    ({"listing": {"source": "europepmc", "query": "q"}, "fulltext": ["ftp"]}, "unknown fulltext fetcher 'ftp'"),
    ({"listing": {"source": "europepmc", "query": "q"}, "fulltext": ["pmc"], "year_rule": "volume_map"}, "needs volumes"),
    ({"listing": {"source": "europepmc", "query": "q"}, "fulltext": ["pmc"], "year_rule": "decade"}, "year_rule must be"),
])
def test_config_errors_are_readable(venue, msg):
    with pytest.raises(ConfigError, match=msg):
        prepare({"venues": {"v": venue}})


def test_local_yaml_overrides(tmp_path):
    (tmp_path / "config.yaml").write_text(
        "contact_email: 'your.name@x'\nrate_limits: {default: 0.5, a: 1}\n"
        "venues: {j: {listing: {source: europepmc, query: J}, fulltext: [pmc]}}\n")
    (tmp_path / "local.yaml").write_text("contact_email: 'uri@bgu'\nrate_limits: {a: 2}\n")
    c = load_config(tmp_path / "config.yaml")
    assert c["contact_email"] == "uri@bgu" and c["rate_limits"] == {"default": 0.5, "a": 2}


def test_missing_config_file(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.yaml")
