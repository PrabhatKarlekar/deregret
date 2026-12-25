"""Origin-guarded Keychain credential helper — secrets NEVER enter LLM context or logs."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

import keyring


class DisallowedOriginError(RuntimeError):
    """Raised when credential injection is attempted on an unexpected hostname."""


def verify_allowed_host(current_url: str, allowed_hosts: set[str]) -> str:
    """Assert current_url uses https and matches an exact allowlisted hostname."""
    parsed = urlparse(current_url)
    if parsed.scheme.lower() != "https":
        raise DisallowedOriginError(
            f"Refusing credential fill on non-HTTPS URL scheme: {parsed.scheme!r}"
        )
    host = (parsed.hostname or "").lower()
    normalized_allow = {h.strip().lower() for h in allowed_hosts if h.strip()}
    if not host or host not in normalized_allow:
        raise DisallowedOriginError(f"Blocked credential fill on unexpected host: {host!r}")
    return host


async def blind_login(
    page: Any,
    *,
    service_name: str,
    email: str,
    allowed_hosts: set[str],
    email_sel: str,
    pass_sel: str,
    submit_sel: str,
    secret_getter: Callable[[str, str], str | None] = keyring.get_password,
) -> dict[str, object]:
    """Fill credentials inside Playwright directly; return ONLY non-secret status."""
    host = verify_allowed_host(str(page.url), allowed_hosts)
    secret = secret_getter(service_name, email)
    if not secret:
        raise RuntimeError(f"Missing macOS Keychain entry for service={service_name!r}.")
    await page.fill(email_sel, email)
    await page.fill(pass_sel, secret)
    await page.click(submit_sel)
    # Explicitly drop local reference and NEVER return secret or take screenshots here.
    del secret
    return {"login_attempted": True, "host": host}
