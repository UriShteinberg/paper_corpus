"""Parsers: JATS, Elsevier XML, PyMuPDF and GROBID TEI all produce clean sections."""

import json

from data import ELS_XML, JATS_RESEARCH, make_pdf, tei
from paper_corpus.parsers import elsevier_xml, grobid, jats, pymupdf_text


def test_parse_jats_research():
    d = jats.parse(JATS_RESEARCH)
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


def test_jats_inside_efetch_wrapper():
    wrapped = b"<pmc-articleset>" + JATS_RESEARCH.split(b"?>", 1)[1].split(b">", 1)[1] + b"</pmc-articleset>"
    d = jats.parse(wrapped)
    assert d and d["title"] == "Predicting mortality with EHR data" and d["sections"]


def test_elsevier_parse():
    d = elsevier_xml.parse(ELS_XML)
    assert d["title"].startswith("Deep learning for sepsis")
    assert d["article_type"] == "research-article"
    assert d["abstract"] == "Background: Sepsis is common.\nFindings: AUROC 0.8."
    assert [(s["heading"], s["level"]) for s in d["sections"]] == [("Introduction", 1), ("Methods", 1), ("Cohort", 2)]
    blob = json.dumps(d)
    assert "TABLE TEXT" not in blob and "FIGURE TEXT" not in blob and "GRAPHICAL" not in blob
    assert "as shown in figure 1." in d["sections"][0]["text"]
    assert d["references"] == ["Singer M. Sepsis-3. JAMA 2016."]
    assert d["keywords"] == ["sepsis"]


def test_pymupdf_parse():
    d = pymupdf_text.parse(make_pdf())
    assert d and "registry" in d["abstract"]
    assert len(d["sections"]) == 1 and d["sections"][0]["heading"] == ""
    assert "Clinical prediction models" in d["sections"][0]["text"]
    assert d["references"] and "Doe J" in d["references"][0]


def test_grobid_tei_parse():
    t = b"""<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader><fileDesc><titleStmt><title>T</title></titleStmt></fileDesc>
    <profileDesc><abstract><div><p>Abs.</p></div></abstract></profileDesc></teiHeader>
    <text><body><div><head n="1">Introduction</head><p>Intro text.</p></div>
    <figure><head>Fig</head><figDesc>NO</figDesc></figure>
    <div><head n="2.1">Data</head><p>Data text.</p><formula>NO</formula><list><item>one</item></list></div>
    <div><head>Discussion</head><p>Disc.</p></div></body>
    <back><div><listBibl><biblStruct><note type="raw_reference">Ref one.</note></biblStruct></listBibl></div></back></text></TEI>"""
    d = grobid.parse(t)
    assert d["title"] == "T" and d["abstract"] == "Abs."
    assert [(s["heading"], s["level"]) for s in d["sections"]] == [("Introduction", 1), ("Data", 2), ("Discussion", 1)]
    assert "NO" not in json.dumps(d["sections"]) and "- one" in d["sections"][1]["text"]
    assert d["references"] == ["Ref one."]


def test_grobid_helper_tei():
    d = grobid.parse(tei(400, ("Introduction", "Methods", "Results")))
    assert [s["heading"] for s in d["sections"]] == ["Introduction", "Methods", "Results"]
    assert d["abstract"] == "Short abstract here."


def test_grobid_unreachable_is_quiet():
    # a real request to a closed port: no exception, just None / False
    assert grobid.process("http://127.0.0.1:9", b"%PDF-1.4", timeout=2) is None


def test_jats_inline_formulas_and_nested_references():
    """Springer/BMC style: LaTeX with a full preamble plus a MathML copy; references in citation-alternatives."""
    x = b"""<article><front><article-meta><title-group><article-title>T</article-title></title-group></article-meta></front>
    <body><sec><title>Methods</title><p>We set <inline-formula id="IEq1"><alternatives><tex-math id="M1">\\documentclass[12pt]{minimal}
    \\usepackage{amsmath}\\usepackage{wasysym}\\setlength{\\oddsidemargin}{-69pt}\\begin{document}$$\\alpha_i$$\\end{document}</tex-math>
    <mml:math xmlns:mml="http://www.w3.org/1998/Math/MathML"><mml:msub><mml:mi>alpha</mml:mi><mml:mi>i</mml:mi></mml:msub></mml:math>
    <inline-graphic/></alternatives></inline-formula> to one and <inline-formula><mml:math xmlns:mml="http://www.w3.org/1998/Math/MathML">
    <mml:mi>k</mml:mi></mml:math></inline-formula> large.</p></sec></body>
    <back><ref-list><ref><citation-alternatives><element-citation><article-title>Nested</article-title></element-citation>
    <mixed-citation>Doe J. Nested ref. 2020.</mixed-citation></citation-alternatives></ref></ref-list></back></article>"""
    d = jats.parse(x)
    assert d["sections"][0]["text"] == "We set \\alpha_i to one and k large."
    assert d["references"] == ["Doe J. Nested ref. 2020."]


IOS_BOX = ("Opening the Personal Gate between Technology and Health Care M. Giacomini et al. (Eds.) © 2026 The Authors. "
           "This article is published online with Open Access by IOS Press and distributed under the terms of the "
           "Creative Commons Attribution Non-Commercial License 4.0 (CC BY-NC 4.0). doi:10.3233/SHTI260480")


def test_grobid_rescues_text_swallowed_with_the_copyright_box():
    """Modelled on MIE 2026 shti260480: GROBID put the copyright box AND the Methods section into a <figure>."""
    methods = " ".join(["Architecture. The synchronisation service maps organ specific records with Python scripts."] * 5)
    t = f"""<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader/><text><body>
      <div><head n="1">Introduction</head><p>Intro text here.</p></div>
      <div><head>{IOS_BOX}</head><p>Paragraph under a furniture heading.</p></div>
      <div><head>Figure 1:</head><p>Text after a caption heading.</p></div>
      <figure><head/><figDesc>{IOS_BOX} 2. Methods {methods}</figDesc></figure>
      <figure><figDesc>Figure 1. A flow chart of the system.</figDesc></figure>
      <figure type="table"><head>Table 1</head><figDesc>NUMBERS 1 2 3</figDesc></figure>
    </body></text></TEI>""".encode()
    d = grobid.parse(t)
    heads = [s["heading"] for s in d["sections"]]
    assert heads == ["Introduction", "", "", ""]
    blob = json.dumps(d["sections"])
    assert "Paragraph under a furniture heading." in blob and "Text after a caption heading." in blob
    assert "synchronisation service" in d["sections"][-1]["text"]
    for junk in ("©", "Open Access", "(Eds.)", "doi:10.3233", "flow chart", "NUMBERS"):
        assert junk not in blob, junk


def test_pdf_papers_use_the_official_abstract():
    from paper_corpus.core.pipeline import assemble
    meta = {"abstract_epmc": "Official complete abstract of the paper.", "title": "T"}
    doc = {"abstract": "to inform improvements.", "sections": [{"heading": "Intro", "level": 1, "text": "Body."}]}
    rec = assemble("p", "mie", 2025, meta, {"name": "MIE"}, dict(doc), "grobid", "book:x.pdf")
    assert rec["abstract"] == "Official complete abstract of the paper."
    assert rec["abstract_extracted"] == "to inform improvements."
    rec = assemble("p", "jx", 2025, meta, {"name": "J"}, dict(doc), "jats", "ncbi_efetch")
    assert rec["abstract"] == "to inform improvements."           # XML abstracts are reliable: kept
