"""Bounded, rate-limited HTTP transport for public LinkedIn HTML pages."""

from __future__ import annotations

import asyncio
import codecs
import logging
import math
import re
import time
from collections.abc import Awaitable, Callable
from email.utils import parsedate_to_datetime
from http.cookiejar import CookieJar, DefaultCookiePolicy
from urllib.parse import urlsplit

import httpx

from opportunities.config.settings import Settings
from opportunities.utils.time import utc_now

logger = logging.getLogger(__name__)
Sleep = Callable[[float], Awaitable[None]]
LINKEDIN_SEARCH_ENDPOINT = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
LINKEDIN_DETAIL_ENDPOINT = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"
LINKEDIN_PUBLIC_JOB_URL = "https://www.linkedin.com/jobs/view/{job_id}"
_LINKEDIN_HOST = "www.linkedin.com"
_LINKEDIN_DETAIL_PATH_RE = re.compile(r"^/jobs-guest/jobs/api/jobPosting/[0-9]{1,30}$")
_LINKEDIN_PUBLIC_PATH_RE = re.compile(r"^/jobs/view/[0-9]{1,30}$")
_MAX_RETRY_DELAY_SECONDS = 60.0
_BLOCK_MARKERS = (
    "captcha-internal",
    "challenge-page",
    "security verification",
    "unusual activity",
)


def is_linkedin_access_challenge(html: str) -> bool:
    """Recognize a known LinkedIn access or verification document."""
    normalized = html.casefold()
    return any(marker in normalized for marker in _BLOCK_MARKERS)


class FetchError(RuntimeError):
    """A sanitized network or response-validation failure."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = False,
        retry_after_seconds: float | None = None,
    ) -> None:
        """Carry a sanitized failure code and optional HTTP status."""
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds


class HttpFetcher:
    """Public HTML client with bounded retries, host pacing, and response sizes."""

    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.AsyncClient | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        """Create a bounded source client or reuse an injected offline client."""
        self.settings = settings
        self._sleep = sleep
        self._owns_client = client is None
        timeout = httpx.Timeout(
            settings.request_timeout_seconds, connect=settings.connect_timeout_seconds
        )
        limits = httpx.Limits(
            max_connections=settings.max_concurrency,
            max_keepalive_connections=settings.max_concurrency,
        )
        # Ambient proxy variables must not change the approved source route.
        self._client = client or httpx.AsyncClient(
            timeout=timeout,
            limits=limits,
            follow_redirects=False,
            trust_env=False,
            headers={
                "User-Agent": settings.user_agent,
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "en-GB,en;q=0.8",
            },
        )
        if "cookie" in self._client.headers:
            raise ValueError("LinkedIn client must not have a Cookie header")
        if self._client.auth is not None or any(
            header in self._client.headers for header in ("authorization", "proxy-authorization")
        ):
            raise ValueError("LinkedIn client must not have authentication configured")
        # Reject cookies at the jar: clearing after each response would race concurrent
        # requests. Injected clients must obey the same unauthenticated-access boundary.
        self._client.cookies = CookieJar(policy=DefaultCookiePolicy(allowed_domains=[]))
        # HTTPX parses Location even without following redirects. Discard it before
        # that parsing so malformed destinations cannot hide the response status.
        self._client.event_hooks["response"].append(_discard_redirect_location)
        self._host_locks: dict[str, asyncio.Lock] = {}
        self._last_request_at: dict[str, float] = {}
        self._blocked_status: int | None = None
        self._blocked_challenge = False

    async def __aenter__(self) -> HttpFetcher:
        return self

    async def __aexit__(self, *_args: object) -> None:
        """Close an owned client, leaving injected clients to their callers."""
        if self._owns_client:
            await self._client.aclose()

    async def get_text(self, url: str) -> str:
        """Fetch approved LinkedIn HTML with bounded transient retries."""
        try:
            parsed = urlsplit(url)
            port = parsed.port
        except ValueError as exc:
            raise FetchError("invalid_url", "LinkedIn request URL is malformed") from exc
        # Host aliases would create separate pacing buckets for the same source.
        hostname = (parsed.hostname or "").casefold()
        # urllib strips some raw controls that HTTPX interprets differently.
        if (
            re.search(r"[\s\x00-\x1f\x7f-\x9f]", url) is not None
            or parsed.scheme.casefold() != "https"
            or hostname != _LINKEDIN_HOST
            or parsed.username is not None
            or parsed.password is not None
            or port not in {None, 443}
            or parsed.fragment
            or not _is_approved_path(parsed.path, parsed.query)
        ):
            raise FetchError(
                "invalid_url",
                "request URL is not an approved LinkedIn HTTPS endpoint",
            )
        # Enforce authorization before creating any network traffic, including retries.
        if not self.settings.linkedin_crawl_authorized:
            raise FetchError(
                "crawl_not_authorized",
                "LinkedIn crawling is disabled until express permission is configured",
            )
        attempt = 0
        previous_failure: FetchError | None = None
        while True:
            self._raise_if_blocked(previous_failure)
            try:
                return await self._request_once(url, previous_failure=previous_failure)
            except FetchError as exc:
                if (
                    not exc.retryable
                    or attempt >= self.settings.max_retries
                    or self._blocked_status is not None
                    or self._blocked_challenge
                ):
                    raise
                backoff = self.settings.retry_backoff_seconds * (2**attempt)
                delay = min(
                    max(backoff, exc.retry_after_seconds or 0.0),
                    _MAX_RETRY_DELAY_SECONDS,
                )
                logger.warning(
                    "retrying LinkedIn request",
                    extra={
                        "error_code": exc.code,
                        "attempt": attempt + 1,
                        "delay_seconds": delay,
                    },
                )
                previous_failure = exc
                await self._sleep(delay)
                attempt += 1

    async def _request_once(self, url: str, *, previous_failure: FetchError | None = None) -> str:
        """Perform one HTTP request and classify its response."""
        host = urlsplit(url).hostname
        if not host:
            raise FetchError("invalid_url", "request URL has no hostname")
        await self._wait_for_host(host.casefold())
        # Another request may have hit a denial while this one waited for pacing.
        self._raise_if_blocked(previous_failure)
        retry_after: float | None = None
        listing_redirect: FetchError | None = None
        source_denied = False
        transient_status: int
        try:
            async with self._client.stream(
                "GET", url, follow_redirects=False, headers={"Accept-Encoding": "identity"}
            ) as response:
                if response.status_code == 301 and _LINKEDIN_PUBLIC_PATH_RE.fullmatch(
                    urlsplit(url).path
                ):
                    # Only the approved original endpoint matters, never Location.
                    # Preserve this listing without blocking unrelated requests.
                    listing_redirect = FetchError(
                        "listing_redirect",
                        "LinkedIn redirected the public listing; listing is inconclusive",
                        status_code=301,
                    )
                    raise listing_redirect
                if 300 <= response.status_code < 400 or response.status_code in {
                    401,
                    403,
                    429,
                }:
                    source_denied = True
                    # In-flight rate limits must never downgrade a stronger source denial.
                    if self._blocked_status is None or self._blocked_status == 429:
                        self._blocked_status = response.status_code
                    raise FetchError(
                        "source_blocked",
                        f"LinkedIn returned HTTP {response.status_code}",
                        status_code=response.status_code,
                    )
                # Other redirects, access denials, and rate limits are stop
                # signals; only server failures are eligible for bounded retries.
                if response.status_code >= 500:
                    transient_status = response.status_code
                    retry_after = _retry_after_seconds(response.headers.get("Retry-After"))
                else:
                    try:
                        return await self._read_text(response)
                    except FetchError as exc:
                        source_denied = exc.code == "source_blocked"
                        raise
        except FetchError:
            if listing_redirect is not None:
                raise listing_redirect from None
            if source_denied:
                self._raise_if_blocked()
            raise
        except Exception as exc:
            # Cleanup cannot hide this request's denial. A sibling's stop must not
            # relabel an independent failure as HTTP 429 and authorize partial output.
            if source_denied:
                self._raise_if_blocked()
            if listing_redirect is not None:
                # Cleanup cannot turn a recognized redirect into a retryable failure.
                raise listing_redirect from exc
            if isinstance(exc, httpx.TimeoutException):
                raise FetchError("timeout", "LinkedIn request timed out", retryable=True) from exc
            if isinstance(exc, httpx.TransportError):
                raise FetchError("transport", "LinkedIn request failed", retryable=True) from exc
            raise

        raise FetchError(
            "transient_http",
            f"LinkedIn returned HTTP {transient_status}",
            status_code=transient_status,
            retryable=True,
            retry_after_seconds=retry_after,
        )

    def _raise_if_blocked(self, previous_failure: FetchError | None = None) -> None:
        """Stop queued requests without disguising an interrupted retry's failure."""
        if previous_failure is not None and (
            self._blocked_challenge or self._blocked_status is not None
        ):
            raise previous_failure
        # Challenges remain blocking even when an in-flight response also returns 429.
        if self._blocked_challenge:
            raise FetchError(
                "source_blocked",
                "LinkedIn returned an access or verification page; collection stopped",
            )
        if self._blocked_status is not None:
            raise FetchError(
                "source_blocked",
                f"LinkedIn returned HTTP {self._blocked_status}; collection stopped",
                status_code=self._blocked_status,
            )

    async def _read_text(self, response: httpx.Response) -> str:
        """Read and validate one successful response without exceeding its byte limit."""
        if response.status_code < 200 or response.status_code >= 300:
            raise FetchError(
                "http_status",
                f"LinkedIn returned HTTP {response.status_code}",
                status_code=response.status_code,
            )

        # HTTPX decompresses before yielding bytes, so counting decoded chunks is too late.
        # Reject compression before reading to keep the response memory bound meaningful.
        content_encoding = response.headers.get("Content-Encoding", "").strip().casefold()
        if content_encoding not in {"", "identity"}:
            raise FetchError("content_encoding", "LinkedIn returned unsupported content encoding")

        # Reject an advertised oversized body early, then bound the streamed bytes because
        # Content-Length can be absent, inaccurate, or smaller than the actual content.
        content_length = response.headers.get("Content-Length")
        if (
            content_length
            and content_length.isdigit()
            and int(content_length) > self.settings.max_response_bytes
        ):
            raise FetchError("response_too_large", "response exceeds configured size limit")
        chunks: list[bytes] = []
        size = 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > self.settings.max_response_bytes:
                raise FetchError("response_too_large", "response exceeds configured size limit")
            chunks.append(chunk)
        body = b"".join(chunks)

        content_type = response.headers.get("Content-Type", "").lower()
        if content_type and not any(item in content_type for item in ("html", "text/plain")):
            raise FetchError("content_type", "LinkedIn did not return HTML")
        encoding = _response_encoding(response, body)
        try:
            html = body.decode(encoding)
        except (LookupError, UnicodeDecodeError) as exc:
            raise FetchError("invalid_text", "LinkedIn returned undecodable HTML") from exc
        if is_linkedin_access_challenge(html):
            self._blocked_challenge = True
            self._raise_if_blocked()
        return html

    async def _wait_for_host(self, host: str) -> None:
        """Apply per-host pacing before an HTTP request."""
        lock = self._host_locks.setdefault(host, asyncio.Lock())
        # Reserve request start times under the lock, but release it during I/O so slow
        # responses do not unnecessarily block later rate-limited requests.
        async with lock:
            now = time.monotonic()
            elapsed = now - self._last_request_at.get(host, 0.0)
            wait_for = self.settings.rate_limit_seconds - elapsed
            if wait_for > 0:
                await self._sleep(wait_for)
            self._last_request_at[host] = time.monotonic()


async def _discard_redirect_location(response: httpx.Response) -> None:
    """Keep redirect decisions independent of an untrusted Location header."""
    if response.is_redirect and "Location" in response.headers:
        del response.headers["Location"]


def _is_approved_path(path: str, query: str) -> bool:
    """Allow only the three fixed public LinkedIn endpoint families."""
    search_path = urlsplit(LINKEDIN_SEARCH_ENDPOINT).path
    if path == search_path:
        return True
    if query:
        return False
    return bool(
        _LINKEDIN_DETAIL_PATH_RE.fullmatch(path) or _LINKEDIN_PUBLIC_PATH_RE.fullmatch(path)
    )


def _response_encoding(response: httpx.Response, body: bytes) -> str:
    """Match HTTPX's post-read encoding selection for a bounded streamed body."""
    if hasattr(response, "_encoding"):
        return response.encoding or "utf-8"
    encoding = response.charset_encoding
    if encoding is not None:
        try:
            codecs.lookup(encoding)
        except LookupError:
            encoding = None
    if encoding is None:
        default_encoding = response.default_encoding
        encoding = default_encoding if isinstance(default_encoding, str) else default_encoding(body)
    return encoding or "utf-8"


def _retry_after_seconds(value: str | None) -> float | None:
    """Parse a nonnegative Retry-After delay; the retry loop applies the upper bound."""
    if not value:
        return None
    try:
        seconds = float(value)
        return max(seconds, 0.0) if math.isfinite(seconds) else None
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
            return max((retry_at - utc_now()).total_seconds(), 0.0)
        except (TypeError, ValueError, OverflowError):
            return None
