"""Research one sub-task: choose queries, search, read pages, summarise findings."""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from pydantic import BaseModel, Field

from app.agents import LLM, UNTRUSTED_DATA_RULE, LLMRequest, data_block
from app.core.errors import ToolError
from app.tools.tavily_search import SearchResult
from app.tools.url_fetcher import Page

MAX_QUERIES = 2
MAX_PAGES = 2
MAX_SOURCES = 6
_PAGE_CHARS = 8_000

QUERY_SYSTEM = f"""You write web search queries for one research task.
Return 1 to {MAX_QUERIES} short, specific, different queries.
{UNTRUSTED_DATA_RULE}"""

SYNTHESIS_SYSTEM = f"""You are a careful researcher. Using only the supplied material, write concise
findings for the task: key facts, figures, dates and disagreements. After each claim, give the
URL that supports it in parentheses. State plainly what the material does not answer.
Do not add facts from memory. Keep it under 600 words.
{UNTRUSTED_DATA_RULE}"""

Search = Callable[[str], Awaitable[list[SearchResult]]]
Fetch = Callable[[str], Awaitable[Page]]


class SearchQueries(BaseModel):
    queries: list[str] = Field(min_length=1)


@dataclass(frozen=True, slots=True)
class FoundSource:
    url: str
    title: str
    snippet: str


@dataclass(frozen=True, slots=True)
class ResearchResult:
    findings: str
    sources: list[FoundSource]


async def research(
    llm: LLM,
    search: Search,
    fetch: Fetch,
    goal: str,
    title: str,
    description: str,
    dependency_findings: Sequence[tuple[str, str]],
    max_tokens: int,
) -> ResearchResult:
    context = "\n\n".join(data_block(name, text[:4000]) for name, text in dependency_findings)
    brief = f"Overall goal: {goal}\nTask: {title}\n{description}"
    if context:
        brief += f"\n\nFindings from prerequisite tasks:\n{context}"

    query_result = await llm(LLMRequest(
        agent_name="researcher", system=QUERY_SYSTEM, prompt=brief,
        max_tokens=min(max_tokens, 2048), effort="low", output_model=SearchQueries,
    ))
    assert isinstance(query_result.parsed, SearchQueries)
    queries = [q.strip() for q in query_result.parsed.queries if q.strip()][:MAX_QUERIES]

    # One failed search or page must not fail the task.
    per_query: list[list[SearchResult]] = []
    for query in queries:
        try:
            per_query.append(await search(query))
        except ToolError:
            continue
    # Take results in turn from each query, keeping the first copy of each URL.
    unique: dict[str, SearchResult] = {}
    for rank in range(max((len(r) for r in per_query), default=0)):
        for results in per_query:
            if rank < len(results):
                unique.setdefault(results[rank].url, results[rank])
    selected = list(unique.values())[:MAX_SOURCES]
    if not selected:
        raise ToolError("Search returned no usable results")

    pages: dict[str, Page] = {}
    for item in selected:
        if len(pages) >= MAX_PAGES:
            break
        try:
            pages[item.url] = await fetch(item.url)
        except ToolError:
            continue  # the search snippet is still usable

    material = "\n\n".join(
        data_block(
            f"{item.title} | {item.url}",
            pages[item.url].text[:_PAGE_CHARS] if item.url in pages else item.snippet,
        )
        for item in selected
    )
    summary = await llm(LLMRequest(
        agent_name="researcher", system=SYNTHESIS_SYSTEM,
        prompt=f"{brief}\n\nMaterial:\n{material}",
        max_tokens=min(max_tokens, 4096), effort="medium",
    ))
    return ResearchResult(
        findings=summary.text,
        sources=[FoundSource(s.url, s.title, s.snippet) for s in selected],
    )
