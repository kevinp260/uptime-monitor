import ipaddress
import socket
from urllib.parse import urlsplit

from django.conf import settings


class UnsafeTargetError(ValueError):
    pass


def _is_blocked_address(address):
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(
        (
            ip.is_private,
            ip.is_loopback,
            ip.is_link_local,
            ip.is_multicast,
            ip.is_reserved,
            ip.is_unspecified,
            # Anything not publicly routable, e.g. 100.64.0.0/10 (carrier-grade NAT,
            # Tailscale addresses and some cloud metadata services such as
            # 100.100.100.200), which is_private does not cover.
            not ip.is_global,
        )
    )


def validate_target_url(url, *, resolve=True, allow_private=None):
    allow_private = settings.ALLOW_PRIVATE_TARGETS if allow_private is None else allow_private
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise UnsafeTargetError("Malformed URL") from exc

    if parsed.scheme not in {"http", "https"}:
        raise UnsafeTargetError("Only HTTP and HTTPS URLs are allowed")
    if not parsed.hostname:
        raise UnsafeTargetError("URL must include a hostname")
    if parsed.username or parsed.password:
        raise UnsafeTargetError("Credentials in monitor URLs are not allowed")

    try:
        literal = ipaddress.ip_address(parsed.hostname)
    except ValueError:
        literal = None

    if literal is not None and not allow_private and _is_blocked_address(literal):
        raise UnsafeTargetError("Private, local, and reserved network targets are disabled")

    if resolve and literal is None and not allow_private:
        target_port = port or (443 if parsed.scheme == "https" else 80)
        # A failed lookup raises socket.gaierror with its errno intact; the checker
        # uses it to tell "name not found" from "no answer from the DNS server".
        addresses = socket.getaddrinfo(parsed.hostname, target_port, type=socket.SOCK_STREAM)
        if not addresses:
            raise socket.gaierror(socket.EAI_NONAME, f"Host {parsed.hostname} could not be resolved")
        for address in {item[4][0] for item in addresses}:
            if _is_blocked_address(address):
                raise UnsafeTargetError("Hostname resolves to a private, local, or reserved address")

    return url
