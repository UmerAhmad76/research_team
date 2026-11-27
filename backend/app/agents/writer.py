"""Synthesise task findings and sources into a Markdown report."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.agents import LLM, UNTRUSTED_DATA_RULE, LLMRequest, data_block

MAX_SOURCES = 40
_FINDINGS_CHARS = 8_000

SYSTEM = f"""You write research reports in Markdown.
Start with a # title and a short summary, then well-organised sections.
Use only the supplied findings. Cite sources with their numbers, like [2]. Cite only numbers in
the source list. Say clearly where evidence is missing, weak or conflicting, including any
research task that failed. Do not write a Sources section: it is added automatically.
Return only the report.
{UNTRUSTED_DATA_RULE}"""


@dataclass(frozen=True, slots=True)
class TaskFindings:
    title: str
    findings: str
    succeeded: bool = True


@dataclass(frozen=True, slots=True)
class CitedSource:
    url: str
    title: str


def format_evidence(tasks: Sequence[TaskFindings], sources: Sequence[CitedSource]) -> str:
    """Shared with the critic so both see the same numbered evidence."""
    findings = "\n\n".join(
        data_block(t.title, t.findings[:_FINDINGS_CHARS]) if t.succeeded
        else data_block(t.title, "RESEARCH FAILED: no findings for this task.")
        for t in tasks
    )
    listing = "\n".join(f"[{i}] {s.title} - {s.url}" for i, s in enumerate(sources, 1))
    return f"Findings:\n{findings}\n\nSource list:\n{data_block('sources', listing)}"


def _sources_section(sources: Sequence[CitedSource]) -> str:
    """Built in code so that report links are never invented by the model."""
    lines = []
    for number, source in enumerate(sources, 1):
        title = re.sub(r"[\[\]<>\r\n]+", " ", source.title).strip() or "Source"
        url = source.url.replace("<", "%3C").replace(">", "%3E").replace(" ", "%20")
        lines.append(f"{number}. {title}: <{url}>")
    return "## Sources\n\n" + "\n".join(lines)


async def write_report(
    llm: LLM,
    goal: str,
    tasks: Sequence[TaskFindings],
    sources: Sequence[CitedSource],
    max_tokens: int,
    previous_draft: str | None = None,
    feedback: str | None = None,
) -> str:
    sources = list(sources)[:MAX_SOURCES]
    prompt = f"Research goal:\n{goal}\n\n{format_evidence(tasks, sources)}"
    if previous_draft is not None:
        body = previous_draft.split("\n## Sources\n")[0]
        prompt += (
            f"\n\nRevise your previous draft.\n{data_block('previous draft', body)}"
            f"\n{data_block('reviewer feedback', feedback or '')}"
            "\nAddress the feedback about the report's quality and return the full new report."
        )
    result = await llm(LLMRequest(
        agent_name="writer", system=SYSTEM, prompt=prompt,
        max_tokens=max_tokens, effort="medium",
    ))
    report = result.text.split("\n## Sources")[0].rstrip()
    return f"{report}\n\n{_sources_section(sources)}" if sources else report
