"""HTTP for untrusted sources: https only, allowed hosts only (redirects too), size caps.

A host entry that starts with "." allows its subdomains. Stdlib only.
"""
from __future__ import annotations

import http.client
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

USER_AGENT = "soundscool"


class FetchError(RuntimeError):
    """A download failed. `status` is the HTTP status, when there was one."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def check(url: str, hosts: set[str]) -> None:
    parts = urlparse(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not any(
            host == h or (h.startswith(".") and host.endswith(h)) for h in hosts):
        raise FetchError(f"refusing to fetch from {parts.scheme}://{parts.hostname}")


class _SameHosts(urllib.request.HTTPRedirectHandler):
    def __init__(self, hosts: set[str]):
        self.hosts = hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check(newurl, self.hosts)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def read(url: str, hosts: set[str], limit: int, sink, agent: str = USER_AGENT) -> None:
    """GET url into sink(chunk)."""
    check(url, hosts)
    opener = urllib.request.build_opener(_SameHosts(hosts))
    req = urllib.request.Request(url, headers={"User-Agent": agent})
    size = 0
    try:
        with opener.open(req, timeout=60) as resp:
            while chunk := resp.read(1 << 16):
                size += len(chunk)
                if size > limit:
                    raise FetchError(f"response larger than {limit} bytes")
                sink(chunk)
    except urllib.error.HTTPError as e:
        raise FetchError(f"HTTP {e.code} from {urlparse(url).hostname}", e.code) from e
    except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
        raise FetchError(f"cannot reach {urlparse(url).hostname}: {e}") from e


def download(url: str, dest: Path, hosts: set[str], limit: int) -> None:
    with open(dest, "wb") as f:
        read(url, hosts, limit, f.write)
