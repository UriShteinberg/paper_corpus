"""The junk-rate validator: each check, duplicate detection, the sample and the stratified score."""

import csv
import json
import random

import pytest

from paper_corpus.core.context import Ctx
from paper_corpus.validate import (check_paper, jaccard_estimate, near_duplicate_pairs, run_validation,
                                   score_audit, sketch)

TOPICS = ["sepsis prediction in intensive care units using gradient boosting on vital signs",
          "medication adherence apps evaluated in a randomized trial of older adults",
          "natural language processing of radiology reports for incidental findings",
          "interoperability of laboratory data with HL7 FHIR across regional hospitals",
          "federated learning for diabetic retinopathy screening in primary care clinics",
          "nurse workload and alert fatigue from clinical decision support systems"]
VOCAB = [f"{a}{b}{c}" for a in ("cli", "mod", "pat", "dat", "eva", "sys", "net", "sig", "res", "lab")
         for b in ("ni", "ra", "to", "ve", "lo") for c in ("cal", "tion", "ment", "ity", "ive", "ing")]
STOPS = ["the", "of", "and", "in", "to", "was", "with", "for", "that", "we", "were", "on", "by", "this"]


def paper_text(topic, seed, n_par=8):
    """Unique English-like text per seed: topic words, stopwords and seed-specific content words."""
    rnd = random.Random(seed)
    topic_words = topic.split()
    paras = []
    for i in range(n_par):
        sent = []
        for _ in range(60):
            r = rnd.random()
            sent.append(rnd.choice(STOPS) if r < 0.4 else rnd.choice(topic_words) if r < 0.6 else rnd.choice(VOCAB))
        paras.append(f"In part {i} of this work on {topic}, " + " ".join(sent) + ".")
    return "\n\n".join(paras)


def doc(pid, topic_i, seed=None, **kw):
    t = TOPICS[topic_i]
    body = kw.pop("body", None) or paper_text(t, seed if seed is not None else hash(pid) % 1000)
    d = {"paper_id": pid, "venue": kw.pop("venue", "jx"), "year": 2025, "parser": kw.pop("parser", "jats"),
         "doi": kw.pop("doi", f"10.1/{pid}"), "title": kw.pop("title", f"A study of {t} in cohort {pid}"),
         "abstract": kw.pop("abstract", f"We studied {t}."),
         "sections": [{"heading": "Introduction", "level": 1, "text": body}],
         "references": ["Ref 1."], "n_words": len(body.split())}
    d.update(kw)
    return d


def test_clean_paper_has_no_severe_flags():
    m, flags = check_paper(doc("p1", 0), "We studied sepsis prediction in intensive care units using gradient "
                                         "boosting on vital signs collected over five years in three hospitals.")
    assert not flags & {"empty_text", "garbled", "not_english", "text_mismatch", "boilerplate"}
    assert m["abstract_overlap"] > 0.5


def test_individual_checks():
    assert "empty_text" in check_paper(doc("e", 0, body="Too short."))[1]
    garbled = doc("g", 0, body=paper_text(TOPICS[0], 1) + " (cid:12)(cid:3)(cid:44)(cid:9)(cid:71) �")
    assert "garbled" in check_paper(garbled)[1]
    glued = doc("g2", 0, body=" ".join(["Thisisalongwordwithoutanyspacesatallinsideit"] * 40 + ["ok"] * 400))
    assert "garbled" in check_paper(glued)[1]
    german = doc("de", 0, body=("Die Studie untersucht die Vorhersage von Sepsis auf Intensivstationen mit "
                                "maschinellem Lernen und Vitalparametern aus drei Krankenhäusern. ") * 30)
    assert "not_english" in check_paper(german)[1]
    headers = "\n".join([paper_text(TOPICS[0], 2)] + ["J. Doe et al. / Sepsis Prediction", "123"] * 4)
    assert "boilerplate" in check_paper(doc("h", 0, body=headers))[1]
    table = paper_text(TOPICS[0], 3) + "\n" + "\n".join(f"{i} 0.{i}3 12.{i} 45 {i}%" for i in range(15))
    assert "table_residue" in check_paper(doc("t", 0, body=table))[1]
    refs = paper_text(TOPICS[0], 4) + "\n" + "\n".join(f"[{i}] Smith J, et al. A paper. JAMIA. 2021;{i}:1-9."
                                                       for i in range(12))
    assert "refs_in_body" in check_paper(doc("r", 0, body=refs))[1]
    assert "eligibility_hint" in check_paper(doc("p", 0, title="Study protocol for a trial of X"))[1]
    assert "eligibility_hint" in check_paper(doc("p2", 0, abstract="In this perspective we argue for Y."))[1]
    unstructured = doc("u", 0)
    unstructured["sections"][0]["heading"] = ""
    assert "unstructured" in check_paper(unstructured)[1]


def test_text_mismatch_catches_wrong_paper():
    official = ("We built a registry of rare diseases using HL7 FHIR, linking genetic laboratories, specialist "
                "clinics and patient organisations; interoperability, consent management and pseudonymisation "
                "were evaluated with registry curators across countries.")
    wrong = doc("w", 4, title="A rare disease registry built on HL7 FHIR")    # body is about retinopathy
    assert "text_mismatch" in check_paper(wrong, official)[1]
    right = doc("ok", 3, title="A rare disease registry built on HL7 FHIR",
                body=paper_text(official, 5))
    assert "text_mismatch" not in check_paper(right, official)[1]


def test_near_duplicate_detection():
    a = paper_text(TOPICS[1], 7, n_par=12)
    b = a.replace("part 3", "section 3")                       # tiny edit
    c = paper_text(TOPICS[2], 8, n_par=12)
    assert jaccard_estimate(sketch(a), sketch(b)) > 0.8
    assert jaccard_estimate(sketch(a), sketch(c)) < 0.5
    pairs = near_duplicate_pairs({"a": sketch(a), "b": sketch(b), "c": sketch(c)})
    assert [(x, y) for x, y, _ in pairs] == [("a", "b")]


def write_corpus(tmp_path, docs):
    ds = tmp_path / "dataset"
    ds.mkdir(parents=True, exist_ok=True)
    with open(ds / "papers.jsonl", "w") as f:
        for d in docs:
            f.write(json.dumps(d) + "\n")


def test_run_validation_and_score(cfg, tmp_path):
    docs = [doc(f"c{i}", i % 6, seed=i, venue=["jx", "mie"][i % 2]) for i in range(40)]
    docs.append(doc("dup", 1, seed=1, doi="10.1/c1"))                       # same DOI as c1
    docs.append(doc("empty", 2, body="Nothing here."))
    docs.append(doc("near", 3, seed=999, body=docs[3]["sections"][0]["text"].replace("part 2", "part two")))
    docs.append(doc("hint", 4, seed=5, title="An overview of federated learning in screening"))
    write_corpus(tmp_path, docs)
    ctx = Ctx(cfg)
    out = run_validation(ctx, {"severe": 3, "flagged": 1, "clean": 6})
    rows = {r["paper_id"]: r for r in csv.DictReader(open(out / "flags.csv"))}
    assert len(rows) == 44
    assert "duplicate_doi" in rows["dup"]["flags"] and "duplicate_doi" in rows["c1"]["flags"]
    assert "empty_text" in rows["empty"]["flags"]
    assert "near_duplicate" in rows["near"]["flags"] and "c3" in rows["near"]["duplicate_of"]
    assert rows["hint"]["stratum"] == "flagged"
    sample = list(csv.DictReader(open(out / "audit_sample.csv")))
    assert [s["stratum"] for s in sample].count("severe") == 3 and len(sample) == 10
    assert {s["venue"] for s in sample if s["stratum"] == "clean"} == {"jx", "mie"}   # spread over venues
    summary = (out / "summary.md").read_text()
    assert "| empty_text | severe | 1 |" in summary and "## Duplicates" in summary

    # label: all severe junk, the flagged one not, one clean junk out of 6
    with open(out / "audit_sample.csv") as f:
        lab = list(csv.DictReader(f))
    for i, r in enumerate(lab):
        junk = r["stratum"] == "severe" or (r["stratum"] == "clean" and i == len(lab) - 1)
        r["junk (y/n)"] = "y" if junk else "n"
        r["junk_reason"] = "duplicate" if junk else ""
    with open(out / "audit_sample.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=lab[0].keys())
        w.writeheader()
        w.writerows(lab)
    strata = json.loads((out / "strata.json").read_text())
    res = score_audit(out / "audit_sample.csv")
    N = sum(strata.values())
    expected = strata["severe"] / N * 1.0 + strata["clean"] / N * (1 / 6)
    assert res["x"] == pytest.approx(expected)
    assert res["ci_low"] < res["x"] < res["ci_high"]
    assert (out / "score.md").read_text().startswith("# Junk-rate estimate")


def test_score_needs_labels(cfg, tmp_path):
    write_corpus(tmp_path, [doc(f"c{i}", i % 6, seed=i) for i in range(5)])
    out = run_validation(Ctx(cfg), {"severe": 1, "flagged": 1, "clean": 2})
    with pytest.raises(ValueError, match="no labelled rows"):
        score_audit(out / "audit_sample.csv")


def test_validate_without_export(cfg):
    assert run_validation(Ctx(cfg)) is None


def test_titles_differing_by_a_number_are_not_duplicates(cfg, tmp_path):
    write_corpus(tmp_path, [doc("a", 0, seed=1, title="Sepsis alerts in practice, part 1: design"),
                            doc("b", 1, seed=2, title="Sepsis alerts in practice, part 2: design"),
                            doc("c", 2, seed=3, title="Sepsis Alerts in Practice, Part 1: Design.")])
    out = run_validation(Ctx(cfg), {"severe": 1, "flagged": 1, "clean": 1})
    rows = {r["paper_id"]: r for r in csv.DictReader(open(out / "flags.csv"))}
    assert "duplicate_title" in rows["a"]["flags"] and "duplicate_title" in rows["c"]["flags"]
    assert "duplicate_title" not in rows["b"]["flags"]


def test_wrong_pdf_is_caught_by_abstract_and_doi_stamp():
    """Modelled on MIE 2026 paper shti260708, whose repository PDF was MIE 2024 paper shti240451."""
    h2h = ("Heart failure is the leading reason for seniors being admitted to hospitals. We evaluated the usability, "
           "usefulness and added value of the H2HCare ambient assisted living system with eleven participants over a "
           "three month field trial, examining quality of life, usability and efficacy of the coaching solution.")
    pain = ("Digital navigation tools may support patients with chronic pain. This pilot study assessed the user "
            "experience of a navigation prototype for pain management consultations, using think aloud sessions, "
            "questionnaires and interviews with patients and clinicians in a university hospital pain centre.")
    body = paper_text("heart failure seniors transitional care coaching", 11) + \
        "\n\nDigital Health and Informatics Innovations (Eds.) Open Access by IOS Press. doi:10.3233/SHTI240451"
    wrong = doc("10_3233_shti260708", 0, body=body, doi="10.3233/shti260708", parser="pymupdf",
                title="Digital Navigation: A UX Pilot Study in the Context of Pain Management", abstract=h2h)
    m, flags = check_paper(wrong, pain)
    assert "text_mismatch" in flags
    assert m["abstract_match"] < 0.3 and m["foreign_doi"] == "10.3233/shti240451"
    right = doc("10_3233_shti240451", 0, body=body, doi="10.3233/shti240451", parser="pymupdf",
                title="An eHealth Coaching Solution to Improve Transitional Care of Seniors with Heart Failure",
                abstract=h2h)
    m2, flags2 = check_paper(right, h2h)
    assert "text_mismatch" not in flags2 and m2["foreign_doi"] == ""


def test_doi_stamp_check_ignores_xml_texts():
    body = paper_text("sepsis alerts", 3) + "\n\nSee also our earlier study (doi:10.1093/jamia/ocab999)."
    m, flags = check_paper(doc("x", 0, body=body, doi="10.1093/jamia/ocae123", parser="jats"))
    assert m["foreign_doi"] == "" and "text_mismatch" not in flags
