"""Async Tavily search client."""

from dataclasses import dataclass

import httpx
from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_random_exponential

from app.core.errors import ToolError

TAVILY_URL = "https://api.tavily.com/search"
# 432/433 are plan or spending limits, so retrying them cannot help.
_RETRY_STATUSES = frozenset({429, 434, 500, 502, 503, 504})


@dataclass(frozen=True, slots=True)
class SearchResult:
    url: str
    title: str
    snippet: str


def _is_transient(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in _RETRY_STATUSES
    return isinstance(exc, httpx.TransportError)


class TavilySearch:
    def __init__(
        self, client: httpx.AsyncClient, api_key: str, max_results: int = 5,
        attempts: int = 3, max_wait: float = 10.0,
    ) -> None:
        self._client = client
        self._api_key = api_key
        self._max_results = max_results
        self._attempts = attempts
        self._max_wait = max_wait

    async def search(self, query: str) -> list[SearchResult]:
        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(self._attempts),
                wait=wait_random_exponential(multiplier=1, max=self._max_wait),
                retry=retry_if_exception(_is_transient),
                reraise=True,
            ):
                with attempt:
                    response = await self._client.post(
                        TAVILY_URL,
                        headers={"Authorization": f"Bearer {self._api_key}"},
                        json={
                            "query": query[:400],
                            "max_results": self._max_results,
                            "search_depth": "basic",
                        },
                    )
                    response.raise_for_status()
            items = response.json()["results"]
            return [
                SearchResult(
                    url=str(item["url"]),
                    title=str(item.get("title") or item["url"]),
                    snippet=str(item.get("content") or "")[:1500],
                )
                for item in items
                if item.get("url")
            ]
        except httpx.HTTPStatusError as exc:
            raise ToolError(f"Tavily returned HTTP {exc.response.status_code}") from exc
        except httpx.HTTPError as exc:
            raise ToolError(f"Tavily request failed: {type(exc).__name__}") from exc
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ToolError("Tavily returned an unexpected response") from exc
