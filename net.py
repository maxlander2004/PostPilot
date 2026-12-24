"""Network safety helpers: block links to internal or private addresses.

Used for the music URL field so the server cannot be told to fetch localhost,
cloud metadata or private network addresses (SSRF).
"""
import ipaddress
import socket
from urllib.parse import urlparse


class UnsafeURLError(ValueError):
    pass


def _is_public_ip(text: str) -> bool:
    ip = ipaddress.ip_address(text)
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_global) and not ip.is_multicast


def validate_public_url(url: str) -> str:
    """Return the URL if it points to a public internet address, else raise."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        raise UnsafeURLError("Music URL must start with http:// or https://.")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise UnsafeURLError("Music URL has no host name.")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".home.arpa")):
        raise UnsafeURLError("Music URL must be a public internet address.")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        raise UnsafeURLError("Music URL has an invalid port.")
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise UnsafeURLError("Music URL host name could not be found.")
    if not infos:
        raise UnsafeURLError("Music URL host name could not be found.")
    for info in infos:
        try:
            public = _is_public_ip(info[4][0])
        except ValueError:
            public = False
        if not public:
            raise UnsafeURLError("Music URL must be a public internet address.")
    return raw
