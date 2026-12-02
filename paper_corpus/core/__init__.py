"""Venue-independent machinery: state database, HTTP client, eligibility rules and the pipeline steps.

Nothing in this package knows about a particular website. Code that talks to a specific service lives in
`sources/` (lists of papers) and `fulltext/` (the papers' text).
"""
