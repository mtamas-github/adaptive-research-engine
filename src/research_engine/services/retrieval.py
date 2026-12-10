"""Bounded original-source retrieval with DNS-pinned connections and redirect checks."""

from __future__ import annotations

import asyncio
import inspect
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx


class UnsafeURL(ValueError):
    pass


class SourceTooLarge(ValueError):
    """The source exceeds the download limit."""


HOST_NOT_FOUND = "host not found"
# Resolver answers meaning the name has no address: not worth retrying soon. Any
# other resolver failure (EAI_AGAIN, EAI_FAIL, system errors) may be temporary.
NO_SUCH_HOST = frozenset(
    code
    for code in (
        socket.EAI_NONAME,
        getattr(socket, "EAI_NODATA", None),
        getattr(socket, "EAI_ADDRFAMILY", None),
    )
    if code is not None
)


class HostNotFound(ValueError):
    """DNS says the host does not exist (or has no address)."""


INVALID_REDIRECT = "invalid redirect"


class InvalidRedirect(ValueError):
    """A redirect response gave no usable destination: no or an empty Location
    header, a malformed destination, or a destination already visited (a loop)."""


async def resolve(resolver: Callable[..., Awaitable[Any]], host: str, port: int) -> list[Any]:
    """Resolve ``host``: a nonexistent host raises ``HostNotFound``; a temporary
    resolver failure raises ``httpx.ConnectError`` so the usual network-error
    handling and retry policy apply."""
    try:
        return list(await resolver(host, port, type=socket.SOCK_STREAM))
    except socket.gaierror as error:
        if error.errno in NO_SUCH_HOST:
            raise HostNotFound(f"{HOST_NOT_FOUND}: {host}") from error
        raise httpx.ConnectError(f"DNS resolution failed for {host}: {error}") from error
    except UnicodeError as error:  # a name that cannot be encoded cannot exist
        raise HostNotFound(f"{HOST_NOT_FOUND}: {host}") from error
    except OSError as error:
        raise httpx.ConnectError(f"DNS resolution failed for {host}: {error}") from error


def canonical_url(url: str) -> str:
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"https", "http"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise UnsafeURL("Only credential-free HTTP(S) URLs are allowed")
    if parsed.port not in {None, 80, 443}:
        raise UnsafeURL("Nonstandard ports are blocked")
    host = parsed.hostname.encode("idna").decode().lower().rstrip(".")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise UnsafeURL("Local hostnames are blocked")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if not address.is_global:
            raise UnsafeURL("Nonpublic addresses are blocked")
    netloc = f"[{host}]" if ":" in host else host
    if parsed.port and parsed.port != (443 if parsed.scheme == "https" else 80):
        netloc += f":{parsed.port}"
    query = urlencode(
        sorted(
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=True)
            if not k.lower().startswith("utm_") and k.lower() not in {"fbclid", "gclid"}
        )
    )
    return urlunsplit((parsed.scheme.lower(), netloc, parsed.path or "/", query, ""))


class Retriever(Protocol):
    async def retrieve(self, url: str) -> bytes: ...


@dataclass
class RetrievedDocument:
    content: bytes
    final_url: str
    redirects: list[str]
    media_type: str
    license_urls: list[str] = field(default_factory=list)


class SafeRetriever:
    def __init__(
        self,
        max_bytes: int = 5_000_000,
        retries: int = 2,
        allowed_domains: list[str] | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: Callable[..., Awaitable[Any]] | None = None,
        url_guard: Callable[[str], Any] | None = None,
        user_agent: str | None = None,
    ) -> None:
        self.max_bytes, self.retries = max_bytes, retries
        self.allowed_domains = allowed_domains or []
        self.transport, self.resolver, self.url_guard = transport, resolver, url_guard
        self.user_agent = user_agent

    async def retrieve(self, url: str) -> bytes:
        for attempt in range(self.retries + 1):
            try:
                return await self._retrieve(url)
            except (httpx.TimeoutException, httpx.NetworkError):
                if attempt == self.retries:
                    raise
                await asyncio.sleep(min(2**attempt, 8))
        raise RuntimeError("Unreachable retry state")

    async def _retrieve(self, url: str) -> bytes:
        return (await self._fetch(url)).content

    async def retrieve_document(self, url: str) -> RetrievedDocument:
        for attempt in range(self.retries + 1):
            try:
                return await self._fetch(url)
            except (httpx.TimeoutException, httpx.NetworkError):
                if attempt == self.retries:
                    raise
                await asyncio.sleep(min(2**attempt, 8))
        raise RuntimeError("Unreachable retry state")

    async def _fetch(self, url: str) -> RetrievedDocument:
        current = canonical_url(url)
        redirects: list[str] = []
        options: dict[str, Any] = {"timeout": 30, "follow_redirects": False, "trust_env": False}
        if self.transport:
            options["transport"] = self.transport
        async with httpx.AsyncClient(**options) as client:
            for _ in range(5):
                if self.url_guard:
                    checked = self.url_guard(current)  # may be async (robots.txt)
                    if inspect.isawaitable(checked):
                        await checked
                parsed = urlsplit(current)
                host = parsed.hostname or ""
                if self.allowed_domains and not any(
                    host == d or host.endswith("." + d) for d in self.allowed_domains
                ):
                    raise UnsafeURL("Source domain is not allowed")
                addresses = await resolve(
                    self.resolver or asyncio.get_running_loop().getaddrinfo,
                    host,
                    parsed.port or (443 if parsed.scheme == "https" else 80),
                )
                ips = {address[4][0] for address in addresses}
                if not ips or any(not ipaddress.ip_address(ip).is_global for ip in ips):
                    raise UnsafeURL("DNS resolved to a nonpublic address")
                # Connect to the checked IP, retaining hostname for TLS validation and HTTP Host.
                ip = sorted(ips)[0]
                target = httpx.URL(current).copy_with(host=ip)
                async with client.stream(
                    "GET",
                    target,
                    headers={
                        "Host": parsed.netloc,
                        "Accept-Encoding": "identity",
                        **({"User-Agent": self.user_agent} if self.user_agent else {}),
                    },
                    extensions={"sni_hostname": host},
                ) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        redirects.append(current)
                        current = _redirect_target(current, response.headers.get("location"))
                        if current in redirects:
                            raise InvalidRedirect(f"{INVALID_REDIRECT}: loop back to {current}")
                        continue
                    response.raise_for_status()
                    if int(response.headers.get("content-length", "0")) > self.max_bytes:
                        raise SourceTooLarge("Source exceeds download limit")
                    chunks, size = [], 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > self.max_bytes:
                            raise SourceTooLarge("Source exceeds download limit")
                        chunks.append(chunk)
                    raw = b"".join(chunks)
                    licenses = [
                        urljoin(current, str(link["url"]))
                        for rel, link in response.links.items()
                        if rel == "license" and link.get("url")
                    ]
                    if "html" in response.headers.get("content-type", ""):
                        from bs4 import BeautifulSoup

                        head = BeautifulSoup(raw, "html.parser").head
                        if head:
                            licenses.extend(
                                urljoin(current, str(link.get("href")))
                                for link in head.find_all("link", rel="license")
                                if link.get("href")
                            )
                    return RetrievedDocument(
                        raw,
                        current,
                        redirects,
                        response.headers.get("content-type", "application/octet-stream"),
                        list(dict.fromkeys(licenses)),
                    )
            raise UnsafeURL("Too many source redirects")


def _redirect_target(current: str, location: str | None) -> str:
    """The canonical destination of a redirect from ``current``. Safety checks are
    unchanged: an unsafe destination still raises ``UnsafeURL``."""
    if not (location or "").strip():
        raise InvalidRedirect(f"{INVALID_REDIRECT}: no destination from {current}")
    try:
        return canonical_url(urljoin(current, (location or "").strip()))
    except UnsafeURL:
        raise
    except ValueError as error:  # urlsplit/urljoin/IDNA reject the destination
        raise InvalidRedirect(
            f"{INVALID_REDIRECT}: malformed destination from {current}"
        ) from error


def extract_text(content: bytes, *, normalize: bool = True) -> str:
    from research_engine.services.document_text import normalize_text

    value = _extract_text(content)
    return normalize_text(value)[0] if normalize else value


def _extract_text(content: bytes) -> str:
    if content.startswith(b"%PDF"):
        # Parsing in a thread avoids blocking the event loop; callers cap input size.
        import io

        from pypdf import PdfReader

        return "\n".join(
            page.extract_text() or "" for page in PdfReader(io.BytesIO(content)).pages[:100]
        )
    from research_engine.services.html_document import decode

    text, _ = decode(content)  # BOM and <meta> declarations; no header is available here
    if "<html" in text.lower() or "<!doctype" in text.lower():
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(text, "html.parser")
        for tag in soup(["script", "style", "iframe", "noscript"]):
            tag.decompose()
        return soup.get_text(" ", strip=True)
    return text
