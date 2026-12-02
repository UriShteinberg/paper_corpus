"""Shared test material: small fake papers (JATS, Elsevier XML, PDFs, a whole volume) and Europe PMC records."""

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


def make_pdf():
    """A small 'proceedings paper' PDF: title, abstract, keywords, body, references."""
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


def epmc_record(i, journal, year, pmcid=True, volume=None, pages=None, pubtype="Journal Article", title=None):
    """A raw Europe PMC 'core' search result, as the API returns it."""
    return {"id": str(1000 + i), "pmid": str(1000 + i), "pmcid": f"PMC{9000 + i}" if pmcid else None,
            "doi": f"10.1/{journal.lower().replace(' ', '')}.{i}", "title": title or f"Study {i}",
            "pubYear": str(year), "pageInfo": pages,
            "journalInfo": {"volume": volume or "1", "journal": {"title": journal}},
            "abstractText": "<h4>Background</h4>Some abstract.", "pubTypeList": {"pubType": [pubtype]},
            "authorList": {"author": [{"fullName": "Doe J"}]}, "isOpenAccess": "Y", "inEPMC": "Y",
            "citedByCount": 3, "license": "cc by"}


PAPERS = [  # (printed id, title, printed pages) inside the fake volume 327
    ("SHTI250001", "Federated learning for sepsis prediction across hospitals", "1-5"),
    ("SHTI250002", "A FHIR registry for rare disease patients in Europe", "6-7"),
    ("SHTI250003", "Nurse attitudes towards clinical decision support alerts", "8-12"),
]


def make_book():
    """3 front-matter pages, then the papers at their printed pages. Paper 3 cites paper 1's DOI."""
    import pymupdf
    doc = pymupdf.open()
    for i in range(3):
        doc.new_page().insert_text((72, 72), f"Front matter page {i + 1}. Preface and table of contents.")
    for sid, title, pages in PAPERS:
        a, b = map(int, pages.split("-"))
        for p in range(a, b + 1):
            page = doc.new_page()
            y = 72
            lines = []
            if p == a:
                lines += [title, f"Abstract. A study about {title.lower()}.", "Keywords. informatics",
                          "1. Introduction"]
            lines += [f"[{sid}] " + LOREM[i:i + 85] for i in range(0, 1100, 85)]
            if sid == "SHTI250003" and p == b:
                lines += ["References", "[1] Doe J. Federated sepsis. Stud Health Technol Inform. doi:10.3233/SHTI250001"]
            if p == a:
                lines += [f"doi:10.3233/{sid}"]
            for line in lines:
                page.insert_text((72, y), line, fontsize=8)
                y += 12
    return doc.tobytes()


def shti_records():
    """Europe PMC records for the three papers in the fake volume plus one that is not in it."""
    recs = []
    for i, (sid, title, pages) in enumerate(PAPERS + [("SHTI250099", "Not in this book at all here", "500-504")]):
        r = epmc_record(300 + i, "Stud Health", 2025, pmcid=False, volume="327", pages=pages, title=title)
        r["doi"] = f"10.3233/{sid.lower()}"
        recs.append(r)
    return recs


def tei(body_words=400, heads=("Introduction", "Methods")):
    """A minimal GROBID TEI answer with numbered sections."""
    body = " ".join(["word"] * (body_words // len(heads)))
    divs = "".join(f'<div><head n="{i + 1}">{h}</head><p>{body}</p></div>' for i, h in enumerate(heads))
    return (f"""<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader><fileDesc><titleStmt><title>T</title></titleStmt>
      </fileDesc><profileDesc><abstract><div><p>Short abstract here.</p></div></abstract></profileDesc></teiHeader>
      <text><body>{divs}</body></text></TEI>""").encode()
