"""Rebuild a run's timeline from `trace_events`, ordered only by `step_index`.

This reconstructs what was recorded. It does not call models or tools again.
"""

import uuid
from dataclasses import dataclass, field
from decimal import Decimal

from app.db.repositories import Record, RunRepository, TraceEventRepository


@dataclass(slots=True)
class AgentTotals:
    events: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: Decimal = Decimal("0")
    latency_ms: int = 0


@dataclass(slots=True)
class Timeline:
    run: Record
    events: list[Record]
    totals: AgentTotals = field(default_factory=AgentTotals)
    by_agent: dict[str, AgentTotals] = field(default_factory=dict)
    missing_steps: list[int] = field(default_factory=list)


def build_timeline(run: Record, events: list[Record]) -> Timeline:
    """Pure function: the same rows in any order give the same timeline."""
    ordered = sorted(events, key=lambda e: e["step_index"])
    timeline = Timeline(run=run, events=ordered)
    for event in ordered:
        agent = timeline.by_agent.setdefault(event["agent_name"], AgentTotals())
        for totals in (timeline.totals, agent):
            totals.events += 1
            totals.tokens_in += event["tokens_in"] or 0
            totals.tokens_out += event["tokens_out"] or 0
            totals.cost_usd += event["cost_usd"] or Decimal("0")
            totals.latency_ms += event["latency_ms"] or 0  # summed, not wall-clock
    if ordered:
        present = {e["step_index"] for e in ordered}
        timeline.missing_steps = [
            step for step in range(1, ordered[-1]["step_index"] + 1) if step not in present
        ]
    return timeline


async def replay_run(
    run_id: uuid.UUID,
    user_id: uuid.UUID,
    runs: RunRepository,
    traces: TraceEventRepository,
) -> Timeline | None:
    run = await runs.get(run_id, user_id)
    if run is None:
        return None
    return build_timeline(run, await traces.list_for_run(run_id, user_id))
