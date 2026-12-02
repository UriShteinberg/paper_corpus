"""Ctx: the bundle of things every step needs, created once per command."""

from pathlib import Path

from .http import Http
from .state import State


class Ctx:
    """Configuration, folders, the state database and the shared HTTP client for one run.

    Attributes:
        cfg     the merged, checked configuration (see config.load_config)
        work    work/ folder: state.sqlite, raw download cache, parsed JSON, logs (stays on your machine)
        out     dataset/ folder: the deliverable written by `export`
        state   the State database
        http    the shared Http client (rate limits, retries, block detection)
        years   (first_year, last_year), inclusive
        venues  {key: venue config} for enabled venues only
        memo    per-run memory shared by plugins, e.g. sources that keep failing, a refused API key,
                search results cached for one `enumerate` pass. It is empty at the start of every command.
    """

    def __init__(self, cfg):
        self.cfg = cfg
        self.work = Path(cfg["paths"]["work_dir"])
        self.out = Path(cfg["paths"]["dataset_dir"])
        for sub in ("cache/xml", "cache/pdf", "cache/tei", "parsed", "logs"):
            (self.work / sub).mkdir(parents=True, exist_ok=True)
        self.state = State(self.work / "state.sqlite")
        self.http = Http(cfg["contact_email"], cfg.get("rate_limits"),
                         brightdata_max=(cfg.get("brightdata") or {}).get("max_requests_per_run", 3000))
        self.years = tuple(cfg["years"])
        self.venues = {k: v for k, v in cfg["venues"].items() if v.get("enabled", True)}
        self.memo = {}

    def min_words(self, venue):
        """Minimum body words for a venue (venue setting, else the global `min_words`)."""
        return int(venue.get("min_words", self.cfg.get("min_words", 800)))
