"""Load, upgrade and check the configuration.

config.yaml   shared settings and the venue list (ships with the code)
local.yaml    personal settings next to it, e.g. contact_email (optional, never shipped, never overwritten);
              for config.yaml any key here overrides, merging nested sections key by key

A second corpus has its own config file, e.g. config_ml.yaml. For it, local.yaml contributes only the personal
keys (PERSONAL_KEYS: email, GROBID, Bright Data), so paths or venue overrides meant for the first corpus never
leak into the second; local_ml.yaml (local_<name without "config_">.yaml) can override anything for it.

load_config() returns one dict with every default filled in, or raises ConfigError with a message that says
exactly which venue and which key is wrong.

Old mi_corpus (v0.5) venue blocks are accepted and upgraded automatically:
    query: ... / route: pmc / fallback: elsevier   ->  listing: {source: europepmc, query: ...}
                                                       fulltext: [pmc, elsevier]
    route: pdf                                     ->  fulltext: [open_pdf] (and min_pages: 0 if not set)
"""

import copy
from pathlib import Path

import yaml

from . import fulltext, sources
from .core.rules import DEFAULT_RULES

DEFAULTS = {
    "years": [2020, 2026],
    "target_total": 1000,
    "seed": 13,
    "min_words": 800,
    "max_failures_before_drop": 25,
    "audit_sample_size": 30,
    "keep_raw_cache": True,
    "paths": {"work_dir": "./work", "dataset_dir": "./dataset", "books_dir": "./books"},
    "grobid": {"url": "http://localhost:8070", "workers": 4, "timeout": 180},
    "brightdata": {"max_requests_per_run": 3000},
    "rate_limits": {"default": 0.5},
    "pdf": {"use_unpaywall": True, "use_landing_page": True},
    "corpus": {"name": "Paper corpus", "description": ""},
}
YEAR_RULES = ("pub_year", "volume", "volume_map")
PLACEHOLDER_EMAIL = "your.name"
PERSONAL_KEYS = ("contact_email", "grobid", "brightdata")


class ConfigError(ValueError):
    """The configuration is incomplete or inconsistent; the message names the venue and key."""


def merge(base, over):
    """Recursive dict merge: values in `over` win; nested dicts are merged key by key; lists are replaced."""
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_config(path="config.yaml"):
    """Read config.yaml (+ local.yaml next to it), fill defaults, upgrade old venue blocks, check everything."""
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"{path} not found. Run commands from the folder that contains config.yaml, "
                          f"or pass --config <path>.")
    cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    local = path.with_name("local.yaml")
    if local.exists():
        over = yaml.safe_load(local.read_text(encoding="utf-8")) or {}
        if path.name != "config.yaml":
            over = {k: v for k, v in over.items() if k in PERSONAL_KEYS}
        cfg = merge(cfg, over)
    if path.name != "config.yaml":
        own = path.with_name("local_" + path.stem.replace("config_", "", 1) + ".yaml")
        if own.exists():
            cfg = merge(cfg, yaml.safe_load(own.read_text(encoding="utf-8")) or {})
    return prepare(cfg)


def prepare(cfg):
    """Fill defaults, upgrade and check a config dict (also used directly by the tests)."""
    cfg = merge(DEFAULTS, copy.deepcopy(cfg))
    cfg["rules"] = merge(DEFAULT_RULES, cfg.get("rules") or {})
    if not cfg.get("contact_email"):
        cfg["contact_email"] = f"{PLACEHOLDER_EMAIL}@example.org"
    years = cfg["years"]
    if not (isinstance(years, (list, tuple)) and len(years) == 2 and int(years[0]) <= int(years[1])):
        raise ConfigError(f"years must be [first, last], got {years!r}")
    try:
        cfg["year_weights"] = {int(k): float(v) for k, v in (cfg.get("year_weights") or {}).items()}
    except (TypeError, ValueError):
        raise ConfigError("year_weights must map years to numbers, e.g. {2026: 3, 2020: 0.5}") from None
    venues = cfg.get("venues") or {}
    if not venues:
        raise ConfigError("config has no venues")
    for key in list(venues):
        venues[key] = _upgrade_venue(key, dict(venues[key] or {}))
        _check_venue(key, venues[key])
    return cfg


def email_is_placeholder(cfg):
    """True while contact_email is still the example value (APIs ask for a real contact address)."""
    return PLACEHOLDER_EMAIL in (cfg.get("contact_email") or "")


def _upgrade_venue(key, v):
    """Translate mi_corpus v0.5 venue keys into the v1 schema; fill the venue name."""
    v.setdefault("name", key)
    if "listing" not in v and "query" in v:
        v["listing"] = {"source": "europepmc", "query": v.pop("query")}
    if "fulltext" not in v and "route" in v:
        route = v.pop("route")
        if route == "pmc":
            v["fulltext"] = ["pmc"] + ([v.pop("fallback")] if v.get("fallback") else [])
        else:
            v["fulltext"] = ["open_pdf"]
            v.setdefault("min_pages", 0)
    v.pop("route", None)
    v.pop("fallback", None)
    return v


def _check_venue(key, v):
    where = f"venue '{key}'"
    listing = v.get("listing")
    if not isinstance(listing, dict) or "source" not in listing:
        raise ConfigError(f"{where}: needs a listing block, e.g. listing: {{source: europepmc, query: '...'}}")
    src = sources.REGISTRY.get(listing["source"])
    if src is None:
        raise ConfigError(f"{where}: unknown listing source '{listing['source']}'. "
                          f"Known: {', '.join(sorted(sources.REGISTRY))}")
    try:
        src.check_config(key, listing)
    except ValueError as e:
        raise ConfigError(str(e)) from None
    chain = v.get("fulltext")
    if not chain or not isinstance(chain, list):
        raise ConfigError(f"{where}: needs a fulltext list, e.g. fulltext: [pmc]")
    for name in chain:
        if name not in fulltext.REGISTRY:
            raise ConfigError(f"{where}: unknown fulltext fetcher '{name}'. "
                              f"Known: {', '.join(sorted(fulltext.REGISTRY))}")
    rule = v.setdefault("year_rule", "pub_year")
    if rule not in YEAR_RULES:
        raise ConfigError(f"{where}: year_rule must be one of {', '.join(YEAR_RULES)}")
    if rule == "volume_map":
        vols = v.get("volumes")
        if not vols:
            raise ConfigError(f"{where}: year_rule volume_map needs volumes: {{<volume>: <year>, ...}}")
        try:
            v["volumes"] = {int(k): int(y) for k, y in vols.items()}
        except (TypeError, ValueError):
            raise ConfigError(f"{where}: volumes must map numbers to years, e.g. {{316: 2024}}") from None
    for k in ("pdf_url_rewrites", "pdf_url_alternatives"):
        for pair in v.get(k) or []:
            if not (isinstance(pair, (list, tuple)) and len(pair) == 2 and all(isinstance(x, str) for x in pair)):
                raise ConfigError(f"{where}: {k} entries must be [from, to] pairs of strings")
    vf = v.get("volume_files")
    if vf is not None:
        if not isinstance(vf, dict) or "doi_pattern" not in vf:
            raise ConfigError(f"{where}: volume_files needs at least doi_pattern")
        if not v.get("volumes"):
            raise ConfigError(f"{where}: volume_files needs the venue's volumes: map")
