"""Fetch a web page and reduce it to text, with SSRF protection.

URLs come from search results, so they are untrusted. Only public http(s) addresses on
ports 80/443 are allowed. The request connects to the exact IP that was checked
(which blocks DNS rebinding), and every redirect is checked again. Environment proxies
are ignored because a proxy would resolve names itself. Keep an egress firewall too.
"""

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx
from bs4 import BeautifulSoup
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_random_exponential

from app.core.errors import ToolError

_MAX_REDIRECTS = 4
_ALLOWED_PORTS = {80, 443}
_TEXT_TYPES = ("text/html", "application/xhtml+xml", "text/plain")
# IPv6 ranges that can embed or translate to private IPv4 addresses.
_BLOCKED_V6 = tuple(
    ipaddress.ip_network(n) for n in ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32")
)

Resolver = Callable[[str, int], Awaitable[list[str]]]


@dataclass(frozen=True, slots=True)
class Page:
    url: str
    title: str
    text: str


class _RetryableStatus(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")


def is_public_address(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif any(ip in network for network in _BLOCKED_V6):
            return False
    return ip.is_global and not ip.is_multicast


async def _system_resolver(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(info[4][0] for info in infos))


def extract_text(body: str, content_type: str) -> tuple[str, str]:
    """Return `(title, text)`."""
    if content_type == "text/plain":
        return "", body.strip()
    soup = BeautifulSoup(body, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    for tag in soup(["script", "style", "noscript", "template", "nav", "header",
                     "footer", "aside", "form", "svg", "iframe", "title"]):
        tag.extract()
    root = soup.find("main") or soup.find("article") or soup.body or soup
    lines = (" ".join(line.split()) for line in root.get_text("\n").splitlines())
    return title, "\n".join(line for line in lines if line)


class URLFetcher:
    def __init__(
        self,
        timeout_seconds: float = 20.0,
        max_bytes: int = 2_000_000,
        max_chars: int = 12_000,
        attempts: int = 2,
        resolver: Resolver = _system_resolver,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        # No keep-alive: a pooled TLS connection to an IP must not serve another host.
        self._client = httpx.AsyncClient(
            timeout=timeout_seconds, follow_redirects=False, trust_env=False,
            limits=httpx.Limits(max_keepalive_connections=0), transport=transport,
        )
        self._deadline = timeout_seconds * 2
        self._max_bytes = max_bytes
        self._max_chars = max_chars
        self._attempts = attempts
        self._resolver = resolver

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _validate(self, url: httpx.URL) -> str:
        """Return the checked IP address to connect to."""
        if url.scheme not in ("http", "https") or not url.host or url.userinfo:
            raise ToolError("Only plain http(s) URLs are allowed")
        port = url.port or (443 if url.scheme == "https" else 80)
        if port not in _ALLOWED_PORTS:
            raise ToolError("Port is not allowed")
        host = url.raw_host.decode("ascii")
        try:
            addresses = await self._resolver(host, port)
        except OSError as exc:
            raise ToolError("Host name could not be resolved") from exc
        if not addresses or not all(is_public_address(a) for a in addresses):
            raise ToolError("URL does not resolve to a public address")
        return addresses[0]

    async def _request(self, url: httpx.URL) -> tuple[str | None, str, str]:
        """Return `(redirect_location, content_type, body)`."""
        ip = await self._validate(url)
        request = self._client.build_request(
            "GET",
            url.copy_with(host=ip),
            headers={
                "Host": url.netloc.decode("ascii"),
                "User-Agent": "ResearchTeamBot/1.0",
                "Accept": ", ".join(_TEXT_TYPES),
                "Accept-Encoding": "identity",  # no decompression bombs
            },
            extensions={"sni_hostname": url.raw_host.decode("ascii")},
        )
        response = await self._client.send(request, stream=True)
        try:
            if response.is_redirect:
                return response.headers.get("location"), "", ""
            if response.status_code == 429 or response.status_code >= 500:
                raise _RetryableStatus(response.status_code)
            if response.status_code != 200:
                raise ToolError(f"Page returned HTTP {response.status_code}")
            content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if content_type not in _TEXT_TYPES:
                raise ToolError(f"Unsupported content type: {content_type or 'missing'}")
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise ToolError("Server sent compressed content despite the request")
            body = bytearray()
            async for chunk in response.aiter_raw():
                body.extend(chunk)
                if len(body) >= self._max_bytes:
                    break  # keep the first max_bytes
            try:
                decoded = bytes(body[: self._max_bytes]).decode(
                    response.charset_encoding or "utf-8", "replace"
                )
            except LookupError:  # unknown charset name
                decoded = bytes(body[: self._max_bytes]).decode("utf-8", "replace")
            return None, content_type, decoded
        finally:
            await response.aclose()

    async def _fetch(self, url: str) -> Page:
        current = httpx.URL(url)
        for _ in range(_MAX_REDIRECTS + 1):
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(self._attempts),
                wait=wait_random_exponential(multiplier=0.5, max=4),
                retry=retry_if_exception(
                    lambda e: isinstance(e, (httpx.TransportError, _RetryableStatus))
                ),
                reraise=True,
            ):
                with attempt:
                    location, content_type, body = await self._request(current)
            if location is not None:
                current = current.join(location)
                continue
            title, text = await asyncio.to_thread(extract_text, body, content_type)
            if not text:
                raise ToolError("Page had no readable text")
            return Page(url=str(current), title=title[:300], text=text[: self._max_chars])
        raise ToolError("Too many redirects")

    async def fetch(self, url: str) -> Page:
        try:
            async with asyncio.timeout(self._deadline):
                return await self._fetch(url)
        except ToolError:
            raise
        except TimeoutError as exc:
            raise ToolError("Page fetch timed out") from exc
        except (httpx.HTTPError, httpx.InvalidURL, _RetryableStatus, ValueError,
                RecursionError) as exc:
            raise ToolError(f"Page fetch failed: {type(exc).__name__}") from exc
