import logging
import socket
import ssl
import time
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit

import httpx
from django.conf import settings

from monitoring.models import CheckResult

from .content_checks import ContentResult, evaluate_content, has_content_checks
from .url_safety import UnsafeTargetError, validate_target_url


logger = logging.getLogger(__name__)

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


class _DeadlineExceeded(Exception):
    """The whole check (redirects and body included) ran past the monitor's timeout."""


class _UnsupportedEncoding(Exception):
    pass


class _BoundedDecoder:
    """Decompress gzip/deflate without ever producing more than requested.

    httpx decompresses each network chunk in full before handing it over, so a small
    compressed response can expand to hundreds of megabytes before any size cap
    applies. Reading raw bytes and decompressing with ``max_length`` keeps memory
    bounded by the cap no matter how compressible the body is.
    """

    def __init__(self, content_encoding):
        encoding = (content_encoding or "").strip().lower()
        if encoding in ("", "identity"):
            self._zlib = None
        elif encoding in ("gzip", "x-gzip"):
            self._zlib = zlib.decompressobj(16 + zlib.MAX_WBITS)
        elif encoding == "deflate":
            self._zlib = zlib.decompressobj(zlib.MAX_WBITS)
            self._raw_deflate_fallback = True
        else:
            raise _UnsupportedEncoding(encoding)
        self._pending = b""

    def decode(self, data, limit):
        if self._zlib is None:
            return data[:limit]
        try:
            out = self._zlib.decompress(self._pending + data, limit)
        except zlib.error:
            # Some servers send raw deflate without the zlib header.
            if getattr(self, "_raw_deflate_fallback", False):
                self._raw_deflate_fallback = False
                self._zlib = zlib.decompressobj(-zlib.MAX_WBITS)
                return self.decode(data, limit)
            raise
        self._raw_deflate_fallback = False
        self._pending = self._zlib.unconsumed_tail
        return out


def _read_capped(response, max_bytes, deadline):
    """Read at most ``max_bytes`` of the decoded body before ``deadline``.

    Returns (bytes, truncated). Memory stays bounded by ``max_bytes`` even for
    compressed bodies, and a server that drip-feeds data cannot hold the check past
    the deadline.
    """
    if response.is_stream_consumed:
        # Already in memory (responses built in-process, e.g. by test transports):
        # httpx has decoded it, so only the size cap applies.
        content = response.content
        return content[:max_bytes], len(content) > max_bytes
    decoder = _BoundedDecoder(response.headers.get("content-encoding"))
    body = bytearray()
    for raw in response.iter_raw():  # no chunk_size: it would wait to fill the chunk
        if time.monotonic() > deadline:
            raise _DeadlineExceeded()
        body += decoder.decode(raw, max_bytes + 1 - len(body))
        if len(body) > max_bytes:
            return bytes(body[:max_bytes]), True
    return bytes(body), False


DNS_NOT_FOUND = "Host could not be resolved: name not found"
DNS_NO_ANSWER = "Host could not be resolved: no answer from the DNS server"
# A lookup the DNS server did not answer is tried once more after this pause, if the
# monitor's timeout leaves room. A name that does not exist is never retried.
DNS_RETRY_DELAY_SECONDS = 1.0
_NAME_NOT_FOUND_ERRNOS = {socket.EAI_NONAME} | ({socket.EAI_NODATA} if hasattr(socket, "EAI_NODATA") else set())


def _dns_message(exc):
    """Which kind of lookup failure: the name does not exist, or the server did not answer."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, socket.gaierror):
            return DNS_NOT_FOUND if exc.errno in _NAME_NOT_FOUND_ERRNOS else DNS_NO_ANSWER
        exc = exc.__cause__ or exc.__context__
    return DNS_NO_ANSWER


def check_http_monitor(monitor):
    """Fetch response headers (and, only for content checks, a capped body prefix).

    Returns a normalized, traceback-free outcome. Response time is always the time to
    the final response's headers, so enabling a content check does not change it.
    The monitor's timeout covers the whole check, including one retry of a DNS lookup
    that got no answer.
    """
    deadline = time.monotonic() + float(monitor.timeout_seconds)
    outcome = _check_once(monitor, deadline)
    if (
        outcome.error_type == CheckResult.ErrorType.DNS_ERROR
        and outcome.error_message == DNS_NO_ANSWER
        and deadline - time.monotonic() > DNS_RETRY_DELAY_SECONDS + 1
    ):
        logger.info("dns lookup got no answer, retrying monitor_id=%s", getattr(monitor, "pk", None))
        time.sleep(DNS_RETRY_DELAY_SECONDS)
        outcome = _check_once(monitor, deadline)
    return outcome


def _check_once(monitor, deadline):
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
                # The timeout covers the whole check: each hop gets only what is left.
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise _DeadlineExceeded()
                headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "gzip, deflate"}
                with client.stream("GET", current_url, headers=headers, timeout=httpx.Timeout(remaining)) as response:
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
                        try:
                            body, truncated = _read_capped(response, max_bytes, deadline)
                        except _UnsupportedEncoding as exc:
                            content = ContentResult(False, f"Response uses an unsupported Content-Encoding ({exc})")
                        except zlib.error:
                            content = ContentResult(False, "Response body could not be decompressed")
                        else:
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
    except (httpx.TimeoutException, _DeadlineExceeded):
        return _failure(
            started,
            CheckResult.ErrorType.TIMEOUT,
            f"Request exceeded {monitor.timeout_seconds} seconds",
            final_url=current_url,
        )
    except socket.gaierror as exc:
        return _failure(started, CheckResult.ErrorType.DNS_ERROR, _dns_message(exc), final_url=current_url)
    except (httpx.ConnectError, httpx.ProxyError) as exc:
        if _caused_by(exc, ssl.SSLError) or "certificate" in str(exc).lower() or "ssl" in str(exc).lower():
            return _failure(
                started,
                CheckResult.ErrorType.TLS_ERROR,
                "TLS certificate or handshake validation failed",
                final_url=current_url,
            )
        if _caused_by(exc, socket.gaierror):
            return _failure(started, CheckResult.ErrorType.DNS_ERROR, _dns_message(exc), final_url=current_url)
        if "name or service" in str(exc).lower():
            return _failure(started, CheckResult.ErrorType.DNS_ERROR, DNS_NOT_FOUND, final_url=current_url)
        if "name resolution" in str(exc).lower():
            return _failure(started, CheckResult.ErrorType.DNS_ERROR, DNS_NO_ANSWER, final_url=current_url)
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
