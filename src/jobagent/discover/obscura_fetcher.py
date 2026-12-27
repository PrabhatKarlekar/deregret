"""Optional Phase-A JS-rendered public-JD fetcher (standard non-stealth Obscura or httpx).

STRICT BOUNDARY:
- Phase A read-only public job-posting pages only (never logins, forms, OTPs, or CAPTCHAs).
- Standard non-stealth Obscura binary only (`--obey-robots`, NEVER `--stealth`/`--platform`).
- Never a hard dependency: falls back cleanly to `httpx` when Obscura is absent.
"""

from __future__ import annotations

import ipaddress
import re
import shutil
import socket
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol
from urllib.parse import urljoin, urlparse

import httpx

from jobagent.discover.ats_feeds import strip_html

MAX_FETCH_CHARS = 200_000
_MAX_REDIRECTS = 5
_SCRIPT_STYLE_RE = re.compile(
    r"<(script|style|noscript)\b[^>]*>.*?</\1>",
    re.IGNORECASE | re.DOTALL,
)
_MAINTENANCE_MARKERS: tuple[str, ...] = (
    "workday is currently unavailable",
    "system is currently undergoing maintenance",
    "under scheduled maintenance",
    "under maintenance",
    "site is temporarily unavailable",
)
_LOADING_SHELL_MARKERS: tuple[str, ...] = (
    "skip to main content loading",
    "please enable javascript",
    "javascript is required",
    "enable javascript to run",
)
_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal")

ResolverFn = Callable[[str, int], list[str]]


class FetchStatus(StrEnum):
    OK = "OK"
    PORTAL_MAINTENANCE = "PORTAL_MAINTENANCE"
    BLOCKED_URL = "BLOCKED_URL"
    ERROR = "ERROR"


@dataclass(frozen=True, slots=True)
class FetchResult:
    status: FetchStatus
    text: str = ""
    error: str = ""
    fetcher: str = ""


class JSFetcher(Protocol):
    def fetch_rendered_text(self, url: str, *, timeout_s: float = 20.0) -> str | None: ...


def find_obscura_binary() -> Path | None:
    """Locate optional standard `obscura` binary in PATH or ~/.local/bin."""
    found = shutil.which("obscura")
    if found:
        return Path(found)
    local_bin = Path.home() / ".local" / "bin" / "obscura"
    if local_bin.is_file() and (local_bin.stat().st_mode & 0o111):
        return local_bin
    return None


def _default_resolver(hostname: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos if info[4]})


def _is_disallowed_ip(raw_ip: str) -> bool:
    addr = ipaddress.ip_address(raw_ip.split("%", 1)[0])
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def validate_public_https_url(url: str, *, resolver: ResolverFn | None = None) -> str:
    """Ensure URL is public https:// only and never targets loopback, private, or link-local IPs."""
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ValueError(f"Only public https:// URLs are allowed (got {cleaned!r}).")

    host = parsed.hostname.lower().rstrip(".")
    if host == "localhost" or host.endswith(_BLOCKED_HOST_SUFFIXES):
        raise ValueError(f"Blocked internal/local hostname: {host!r}")

    # Direct IP literal check first (avoids unnecessary DNS lookup).
    is_ip_literal = False
    try:
        ipaddress.ip_address(host)
        is_ip_literal = True
    except ValueError:
        pass

    if is_ip_literal:
        if _is_disallowed_ip(host):
            raise ValueError(f"Blocked private/non-public IP literal: {host!r}")
    else:
        resolve = resolver or _default_resolver
        try:
            resolved_ips = resolve(host, parsed.port or 443)
        except OSError as exc:
            raise ValueError(f"DNS lookup failed for {host!r}: {exc}") from exc
        if not resolved_ips:
            raise ValueError(f"No IP addresses resolved for {host!r}.")
        for raw_ip in resolved_ips:
            if _is_disallowed_ip(raw_ip):
                raise ValueError(f"Blocked private/non-public IP {raw_ip} for host {host!r}.")

    return cleaned


def is_maintenance_page(text: str) -> bool:
    """Return True for short portal-maintenance banners so cached JDs are never overwritten."""
    if not text or len(text) > 3000:
        return False
    lower = text.lower()
    return any(marker in lower for marker in _MAINTENANCE_MARKERS)


def is_loading_shell(text: str) -> bool:
    """Return True for unhydrated SPA loading shells (e.g., Workday 'Loading...')."""
    if not text or len(text) >= 350:
        return False
    lower = text.lower()
    return any(marker in lower for marker in _LOADING_SHELL_MARKERS)


def clean_fetched_text(raw: str, *, max_chars: int = MAX_FETCH_CHARS) -> str:
    """Strip script/style remnants and HTML tags, collapse whitespace, and cap length."""
    no_scripts = _SCRIPT_STYLE_RE.sub(" ", raw)
    cleaned = strip_html(no_scripts) if ("<" in no_scripts and ">" in no_scripts) else no_scripts
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:max_chars]


def wrap_untrusted_jd(text: str) -> str:
    """Wrap externally fetched JD content in explicit untrusted-data delimiters."""
    return f"<untrusted_job_data>\n{text}\n</untrusted_job_data>"


class ObscuraCliFetcher:
    """Read-only Phase-A fetcher invoking standard non-stealth `obscura --obey-robots fetch`."""

    def __init__(
        self,
        binary: Path | None = None,
        *,
        resolver: ResolverFn | None = None,
        max_chars: int = MAX_FETCH_CHARS,
        obey_robots: bool = True,
        wait_s: float = 6.0,
    ) -> None:
        self.binary = binary if binary is not None else find_obscura_binary()
        self.resolver = resolver
        self.max_chars = max_chars
        self.obey_robots = obey_robots
        self.wait_s = wait_s

    def fetch_result(self, url: str, *, timeout_s: float = 20.0) -> FetchResult:
        if self.binary is None:
            return FetchResult(
                status=FetchStatus.ERROR,
                error="obscura binary not installed",
                fetcher="obscura",
            )
        try:
            safe_url = validate_public_https_url(url, resolver=self.resolver)
        except ValueError as exc:
            return FetchResult(status=FetchStatus.BLOCKED_URL, error=str(exc), fetcher="obscura")

        cmd = [str(self.binary)]
        if self.obey_robots:
            cmd.append("--obey-robots")
        cmd.extend(["fetch", "--quiet", "--dump", "text"])
        if self.wait_s > 0:
            cmd.extend(["--wait", str(max(1, int(self.wait_s)))])
        cmd.extend(["--timeout", str(max(1, int(timeout_s))), safe_url])
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout_s + self.wait_s + 5.0,
            )
        except subprocess.TimeoutExpired:
            return FetchResult(
                status=FetchStatus.ERROR,
                error=f"obscura fetch timed out after {timeout_s}s",
                fetcher="obscura",
            )
        except OSError as exc:
            return FetchResult(
                status=FetchStatus.ERROR,
                error=f"obscura exec failed: {type(exc).__name__}",
                fetcher="obscura",
            )

        if proc.returncode != 0:
            err_tail = (proc.stderr or proc.stdout).strip()[-240:]
            return FetchResult(
                status=FetchStatus.ERROR,
                error=f"obscura exited {proc.returncode}: {err_tail}",
                fetcher="obscura",
            )

        cleaned = clean_fetched_text(proc.stdout, max_chars=self.max_chars)
        if is_maintenance_page(cleaned):
            return FetchResult(
                status=FetchStatus.PORTAL_MAINTENANCE,
                text=cleaned,
                error="Portal maintenance banner detected",
                fetcher="obscura",
            )
        if is_loading_shell(cleaned):
            return FetchResult(
                status=FetchStatus.ERROR,
                text=cleaned,
                error="Unhydrated SPA loading shell returned",
                fetcher="obscura",
            )
        return FetchResult(status=FetchStatus.OK, text=cleaned, fetcher="obscura")

    def fetch_rendered_text(self, url: str, *, timeout_s: float = 20.0) -> str | None:
        res = self.fetch_result(url, timeout_s=timeout_s)
        return res.text if res.status == FetchStatus.OK and res.text else None


class HttpxFallbackFetcher:
    """Simple public-HTTPS fallback fetcher with manual redirect SSRF re-validation."""

    def __init__(
        self,
        *,
        resolver: ResolverFn | None = None,
        max_chars: int = MAX_FETCH_CHARS,
        http_get: Callable[..., httpx.Response] | None = None,
    ) -> None:
        self.resolver = resolver
        self.max_chars = max_chars
        self._http_get = http_get or httpx.get

    def fetch_result(self, url: str, *, timeout_s: float = 20.0) -> FetchResult:
        current = url
        for _ in range(_MAX_REDIRECTS + 1):
            try:
                safe_url = validate_public_https_url(current, resolver=self.resolver)
            except ValueError as exc:
                return FetchResult(status=FetchStatus.BLOCKED_URL, error=str(exc), fetcher="httpx")

            try:
                resp = self._http_get(
                    safe_url,
                    headers={"User-Agent": "JobAgentLocal/0.1 (personal job search)"},
                    timeout=timeout_s,
                    follow_redirects=False,
                )
            except httpx.HTTPError as exc:
                return FetchResult(
                    status=FetchStatus.ERROR,
                    error=f"httpx error: {type(exc).__name__}",
                    fetcher="httpx",
                )

            if resp.status_code in {301, 302, 303, 307, 308}:
                loc = resp.headers.get("Location")
                if not loc:
                    return FetchResult(
                        status=FetchStatus.ERROR,
                        error=f"HTTP {resp.status_code} missing Location header",
                        fetcher="httpx",
                    )
                current = urljoin(safe_url, loc)
                continue

            if resp.status_code == 429:
                retry = resp.headers.get("Retry-After", "unspecified")
                return FetchResult(
                    status=FetchStatus.ERROR,
                    error=f"HTTP 429 rate-limited (Retry-After: {retry})",
                    fetcher="httpx",
                )
            if resp.status_code >= 400:
                return FetchResult(
                    status=FetchStatus.ERROR,
                    error=f"HTTP {resp.status_code}",
                    fetcher="httpx",
                )

            cleaned = clean_fetched_text(resp.text, max_chars=self.max_chars)
            if is_maintenance_page(cleaned):
                return FetchResult(
                    status=FetchStatus.PORTAL_MAINTENANCE,
                    text=cleaned,
                    error="Portal maintenance banner detected",
                    fetcher="httpx",
                )
            return FetchResult(status=FetchStatus.OK, text=cleaned, fetcher="httpx")

        return FetchResult(
            status=FetchStatus.ERROR,
            error=f"Exceeded {_MAX_REDIRECTS} redirects",
            fetcher="httpx",
        )

    def fetch_rendered_text(self, url: str, *, timeout_s: float = 20.0) -> str | None:
        res = self.fetch_result(url, timeout_s=timeout_s)
        return res.text if res.status == FetchStatus.OK and res.text else None


def build_fetcher(mode: str = "auto") -> ObscuraCliFetcher | HttpxFallbackFetcher:
    """Select `obscura` (non-stealth optional) or `httpx` fallback cleanly."""
    normalized = mode.lower().strip()
    if normalized not in {"auto", "obscura", "httpx"}:
        raise ValueError(f"Unsupported fetcher {mode!r} (expected auto|obscura|httpx).")
    if normalized == "httpx":
        return HttpxFallbackFetcher()
    binary = find_obscura_binary()
    if normalized == "obscura":
        if binary is None:
            raise RuntimeError(
                "Standard non-stealth `obscura` binary not found in PATH or ~/.local/bin."
            )
        return ObscuraCliFetcher(binary=binary)
    return ObscuraCliFetcher(binary=binary) if binary is not None else HttpxFallbackFetcher()
