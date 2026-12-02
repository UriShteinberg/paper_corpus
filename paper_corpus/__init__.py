"""paper_corpus: build a plain-text corpus of scientific papers from open, permitted sources.

The program runs as a few separate steps (see README.md):

    enumerate  ->  books (optional)  ->  fetch  ->  reparse (optional)  ->  export

Which venues to collect, and where their papers come from, is decided entirely by config.yaml.
The code itself is venue-independent and split into four parts:

    core/      the machinery every venue shares: state database, HTTP client, eligibility rules,
               and the pipeline steps themselves
    sources/   listing sources, which answer "which papers exist in this venue?" (Europe PMC today)
    fulltext/  full-text fetchers, which answer "where can I get this paper's text?"
               (PubMed Central, the Elsevier API, open PDFs, whole proceedings volumes)
    parsers/   turn a raw file (JATS XML, Elsevier XML, PDF) into clean sections of plain text

Adding a new venue that an existing source covers needs only a few lines of YAML. Adding a new kind of
source (for example OpenReview or the ACL Anthology) means writing one small plugin class; see
docs/adding_a_source.md.
"""

__version__ = "2.0.2"
