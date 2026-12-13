"""Deny-by-default SSRF protection for outbound HTTP and Playwright requests."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

from fastapi import HTTPException, status

from app.core.config import get_settings

_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address, allow_localhost: bool) -> bool:
    if ip_obj.is_loopback and allow_localhost:
        return False
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or (isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_NET)
    )


def validate_outbound_url(url: str, *, allow_localhost: bool | None = None) -> str:
    """Validate URL scheme, credentials, and resolved IP addresses against SSRF.

    Raises HTTPException(400) if the URL targets a disallowed scheme or private/internal IP.
    """
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only http:// and https:// URLs with a valid host are allowed.",
        )

    if parsed.username or parsed.password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Embedded credentials in URLs are not permitted.",
        )

    settings = get_settings()
    allow_local = settings.allow_localhost_targets if allow_localhost is None else allow_localhost
    hostname = parsed.hostname.lower()

    if not allow_local and hostname in ("localhost", "localhost.localdomain"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Target host 'localhost' is blocked by SSRF policy.",
        )

    # Direct IP literal check
    try:
        ip_literal = ipaddress.ip_address(hostname)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if _is_disallowed_ip(ip_literal, allow_local):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Target IP '{hostname}' is blocked by SSRF policy.",
            )
        return url

    # DNS resolution check
    try:
        infos = socket.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror:
        # Unresolvable external hostnames will fail cleanly at transport layer
        return url

    for info in infos:
        raw_ip = info[4][0].split("%")[0]
        try:
            ip_obj = ipaddress.ip_address(raw_ip)
        except ValueError:
            continue
        if _is_disallowed_ip(ip_obj, allow_local):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Resolved target IP '{raw_ip}' is blocked by SSRF policy.",
            )

    return url
