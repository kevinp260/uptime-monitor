import socket
import ssl
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit

import httpx
from django.conf import settings

from monitoring.models import CheckResult

from .content_checks import evaluate_content, has_content_checks
from .url_safety import UnsafeTargetError, validate_target_url


USER_AGENT = "SelfHostedUptimeMonitor/1.0"
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
MAX_REDIRECTS = 10


@dataclass(frozen=True)
class CheckOutcome:
    success: bool
    status_code: int | None = None
    response_time_ms: int | None = None
    error_type: str = ""
    error_message: str = ""
    final_url: str = ""
    tls_expires_at: datetime | None = None
    tls_host: str = ""


def _elapsed_ms(started):
    return max(0, round((time.monotonic() - started) * 1000))


def _caused_by(exc, exception_type):
    current = exc
    seen = set()
    while current is not None and id(current) not in seen:
        if isinstance(current, exception_type):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


def _failure(started, error_type, message, *, status_code=None, final_url=""):
    return CheckOutcome(
        success=False,
        status_code=status_code,
        response_time_ms=_elapsed_ms(started),
        error_type=error_type,
        error_message=str(message)[:1000],
        final_url=str(final_url)[:2048],
    )


def _certificate_expiry(response):
    """Return the verified peer certificate's notAfter for an HTTPS response, else None.

    Must be called while the streamed response is still open. Any failure here is
    informational only and never turns a healthy check into a failed one.
    """
    try:
        stream = response.extensions.get("network_stream")
        ssl_object = stream.get_extra_info("ssl_object") if stream is not None else None
        if ssl_object is None:
            return None
        not_after = (ssl_object.getpeercert() or {}).get("notAfter")
        if not not_after:
            return None
        return datetime.fromtimestamp(ssl.cert_time_to_seconds(not_after), tz=UTC)
    except Exception:
        return None


def _read_capped(response, max_bytes):
    """Read at most ``max_bytes`` of the decoded body. Returns (bytes, truncated)."""
    chunks = []
    size = 0
    for chunk in response.iter_bytes():
        remaining = max_bytes - size
        if len(chunk) > remaining:
            chunks.append(chunk[:remaining])
            return b"".join(chunks), True
        chunks.append(chunk)
        size += len(chunk)
    return b"".join(chunks), False


def check_http_monitor(monitor):
    """Fetch response headers (and, only for content checks, a capped body prefix).

    Returns a normalized, traceback-free outcome. Response time is always the time to
    the final response's headers, so enabling a content check does not change it.
    """
    started = time.monotonic()
    wants_content = has_content_checks(monitor)
    max_bytes = getattr(settings, "CONTENT_CHECK_MAX_BYTES", 131072)
    current_url = monitor.url
    tls_expires_at = None
    tls_host = ""
    try:
        timeout = httpx.Timeout(float(monitor.timeout_seconds))
        with httpx.Client(timeout=timeout, follow_redirects=False, verify=True) as client:
            for redirect_count in range(MAX_REDIRECTS + 1):
                validate_target_url(current_url, resolve=True)
                with client.stream("GET", current_url, headers={"User-Agent": USER_AGENT}) as response:
                    status_code = response.status_code
                    final_url = str(response.url)
                    location = response.headers.get("location")
                    reason = response.reason_phrase or ""
                    expires = _certificate_expiry(response)
                    if expires and (tls_expires_at is None or expires < tls_expires_at):
                        tls_expires_at = expires
                        tls_host = (urlsplit(final_url).hostname or "")[:253]
                    headers_ms = _elapsed_ms(started)
                    is_redirect = monitor.follow_redirects and status_code in REDIRECT_STATUSES and location
                    status_ok = monitor.expected_status_min <= status_code <= monitor.expected_status_max
                    content = None
                    if wants_content and status_ok and not is_redirect:
                        body, truncated = _read_capped(response, max_bytes)
                        content = evaluate_content(
                            monitor, body, truncated=truncated, max_bytes=max_bytes, encoding=response.encoding
                        )

                if monitor.follow_redirects and status_code in REDIRECT_STATUSES and location:
                    if redirect_count == MAX_REDIRECTS:
                        return _failure(
                            started,
                            CheckResult.ErrorType.HTTP_ERROR,
                            f"Too many redirects (more than {MAX_REDIRECTS})",
                            status_code=status_code,
                            final_url=final_url,
                        )
                    current_url = urljoin(final_url, location)
                    continue

                elapsed = headers_ms
                if status_ok and content is not None and not content.ok:
                    return CheckOutcome(
                        success=False,
                        status_code=status_code,
                        response_time_ms=elapsed,
                        error_type=CheckResult.ErrorType.CONTENT_ERROR,
                        error_message=content.message[:1000],
                        final_url=final_url,
                    )
                if status_ok:
                    return CheckOutcome(
                        success=True,
                        status_code=status_code,
                        response_time_ms=elapsed,
                        final_url=final_url,
                        tls_expires_at=tls_expires_at,
                        tls_host=tls_host,
                    )
                detail = f"HTTP {status_code}" + (f" {reason}" if reason else "")
                return _failure(
                    started,
                    CheckResult.ErrorType.HTTP_ERROR,
                    detail,
                    status_code=status_code,
                    final_url=final_url,
                )
    except UnsafeTargetError as exc:
        return _failure(started, CheckResult.ErrorType.INVALID_URL, exc, final_url=current_url)
    except (httpx.InvalidURL, ValueError) as exc:
        return _failure(started, CheckResult.ErrorType.INVALID_URL, f"Invalid URL: {exc}", final_url=current_url)
    except httpx.TimeoutException:
        return _failure(
            started,
            CheckResult.ErrorType.TIMEOUT,
            f"Request exceeded {monitor.timeout_seconds} seconds",
            final_url=current_url,
        )
    except socket.gaierror:
        return _failure(started, CheckResult.ErrorType.DNS_ERROR, "Host could not be resolved", final_url=current_url)
    except (httpx.ConnectError, httpx.ProxyError) as exc:
        if _caused_by(exc, ssl.SSLError) or "certificate" in str(exc).lower() or "ssl" in str(exc).lower():
            return _failure(
                started,
                CheckResult.ErrorType.TLS_ERROR,
                "TLS certificate or handshake validation failed",
                final_url=current_url,
            )
        if _caused_by(exc, socket.gaierror) or "name or service" in str(exc).lower():
            return _failure(started, CheckResult.ErrorType.DNS_ERROR, "Host could not be resolved", final_url=current_url)
        return _failure(started, CheckResult.ErrorType.CONNECTION_ERROR, "Connection failed", final_url=current_url)
    except httpx.HTTPError as exc:
        return _failure(started, CheckResult.ErrorType.UNKNOWN_ERROR, f"HTTP client error: {exc}", final_url=current_url)
    except OSError as exc:
        return _failure(
            started,
            CheckResult.ErrorType.UNKNOWN_ERROR,
            f"Network operating system error: {exc}",
            final_url=current_url,
        )
