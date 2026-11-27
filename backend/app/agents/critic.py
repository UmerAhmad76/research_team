"""Score a report draft and give actionable feedback."""

from collections.abc import Sequence

from pydantic import BaseModel, Field

from app.agents import LLM, UNTRUSTED_DATA_RULE, LLMRequest, data_block
from app.agents.writer import MAX_SOURCES, CitedSource, TaskFindings, format_evidence

SYSTEM = f"""You are a strict, fair research editor. Score the draft from 0 to 10 on: answering the
goal, faithfulness to the findings, correct citations, clarity and honest treatment of gaps.
8 or higher means ready to publish. Do not mark the draft down for evidence the researchers
did not find, if the draft states the gap honestly. Give specific, actionable feedback.
Set passed to true only if the score is at least the pass mark.
{UNTRUSTED_DATA_RULE}"""


class Critique(BaseModel):
    score: float = Field(ge=0, le=10)
    passed: bool
    feedback: str = Field(min_length=1)


async def critique(
    llm: LLM,
    goal: str,
    draft: str,
    tasks: Sequence[TaskFindings],
    sources: Sequence[CitedSource],
    pass_score: float,
    max_tokens: int,
) -> Critique:
    result = await llm(LLMRequest(
        agent_name="critic", system=SYSTEM,
        prompt=(
            f"Research goal:\n{goal}\nPass mark: {pass_score}\n\n"
            f"{format_evidence(tasks, list(sources)[:MAX_SOURCES])}\n\n"
            f"Draft:\n{data_block('draft', draft)}"
        ),
        max_tokens=min(max_tokens, 4096), effort="medium", output_model=Critique,
    ))
    assert isinstance(result.parsed, Critique)
    # The score decides. The model's own `passed` flag cannot override the threshold.
    return result.parsed.model_copy(update={"passed": result.parsed.score >= pass_score})
