"""HTTP client: polite per-host rate limiting, retries, and a Bright Data Web Unlocker fallback
that is used only when a public page answers a normal request with bot protection."""

import logging
import os
import time
from collections import Counter
from urllib.parse import urlparse

import requests

log = logging.getLogger(__name__)

BLOCK_MARKERS = (b"cf-chl", b"Just a moment...", b"challenge-platform", b"Attention Required",
                 b"g-recaptcha", b"hcaptcha", b"Access Denied")
UNLOCKER_ENDPOINT = "https://api.brightdata.com/request"


class Http:
    HOST_BLOCK_LIMIT = 3   # after this many consecutive blocks, stop trying the host directly

    def __init__(self, email, rate_limits=None, timeout=(10, 30), brightdata_max=3000):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = f"mi-corpus/0.1 (academic text corpus; mailto:{email})"
        self.rate_limits = dict(rate_limits or {})
        self.default_interval = float(self.rate_limits.pop("default", 0.5))
        self.timeout = timeout
        self._last = {}
        self.bd_key = os.environ.get("BRIGHTDATA_API_KEY")
        self.bd_zone = os.environ.get("BRIGHTDATA_ZONE")
        self.bd_max = brightdata_max
        self.unlocker_calls = 0
        self.host_blocks = Counter()

    # ---------- basics ----------
    def _wait(self, url):
        host = urlparse(url).netloc
        interval = float(self.rate_limits.get(host, self.default_interval))
        dt = time.monotonic() - self._last.get(host, 0.0)
        if dt < interval:
            time.sleep(interval - dt)
        self._last[host] = time.monotonic()

    def get(self, url, params=None, retries=4, headers=None, timeout=None):
        """GET with retries on network errors, 429 and 5xx. Returns Response or None."""
        for attempt in range(retries):
            self._wait(url)
            try:
                r = self.s.get(url, params=params, timeout=timeout or self.timeout, headers=headers,
                               allow_redirects=True)
            except requests.RequestException as e:
                log.debug("GET %s failed (%s), attempt %d", url, e, attempt + 1)
                time.sleep(2 ** attempt)
                continue
            if r.status_code == 429 or r.status_code >= 500:
                wait = r.headers.get("Retry-After")
                wait = float(wait) if wait and wait.isdigit() else 2 ** (attempt + 1)
                log.debug("GET %s -> %d, retrying in %.0fs", url, r.status_code, wait)
                time.sleep(min(wait, 60))
                if attempt == retries - 1:
                    return r
                continue
            return r
        return None

    def get_json(self, url, params=None, timeout=None):
        r = self.get(url, params=params, timeout=timeout)
        if r is None or not r.ok:
            log.debug("JSON GET %s -> %s", url, None if r is None else r.status_code)
            return None
        try:
            return r.json()
        except ValueError:
            return None

    # ---------- blocking + unlocker ----------
    @staticmethod
    def looks_blocked(r):
        if r is None:
            return True
        if r.status_code in (401, 403, 429, 503):
            return True
        ctype = r.headers.get("Content-Type", "")
        if "html" in ctype:
            head = r.content[:30000]
            return any(m in head for m in BLOCK_MARKERS)
        return False

    @property
    def unlocker_enabled(self):
        return bool(self.bd_key and self.bd_zone) and self.unlocker_calls < self.bd_max

    def unlock(self, url):
        """Fetch a URL through Bright Data Web Unlocker. Returns bytes or None."""
        if not self.unlocker_enabled:
            return None
        self.unlocker_calls += 1
        try:
            r = self.s.post(
                UNLOCKER_ENDPOINT,
                json={"zone": self.bd_zone, "url": url, "format": "raw"},
                headers={"Authorization": f"Bearer {self.bd_key}"},
                timeout=180,
            )
        except requests.RequestException as e:
            log.warning("Bright Data request failed for %s: %s", url, e)
            return None
        if not r.ok:
            log.warning("Bright Data returned %d for %s: %s", r.status_code, url, r.text[:200])
            return None
        log.debug("Bright Data unlocked %s (%d bytes)", url, len(r.content))
        return r.content

    def fetch_robust(self, url):
        """Direct GET; on bot protection or failure, retry via the unlocker.
        Returns (content_bytes, final_url, via) or (None, url, reason)."""
        host = urlparse(url).netloc
        status = "host_blocked"
        if self.host_blocks[host] < self.HOST_BLOCK_LIMIT:
            t0 = time.monotonic()
            r = self.get(url, retries=2)
            if r is not None and r.ok and not self.looks_blocked(r):
                self.host_blocks[host] = 0
                return r.content, r.url, "direct"
            status = None if r is None else r.status_code
            if self.looks_blocked(r):
                self.host_blocks[host] += 1
                if self.host_blocks[host] == self.HOST_BLOCK_LIMIT:
                    log.info("%s blocks direct requests; %s", host,
                             "using Bright Data from now on" if self.unlocker_enabled
                             else "skipping it (no Bright Data keys)")
            log.debug("direct GET %s -> %s in %.1fs", url, status, time.monotonic() - t0)
        if self.unlocker_enabled:
            content = self.unlock(url)
            if content:
                return content, url, "brightdata"
        return None, url, f"blocked_or_failed(status={status})"
