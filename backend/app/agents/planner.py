"""Decompose a research goal into a small DAG of sub-tasks."""

from graphlib import CycleError, TopologicalSorter

from pydantic import BaseModel, Field, model_validator

from app.agents import LLM, LLMRequest

MAX_TASKS = 6

SYSTEM = f"""You plan research for a team of web researchers.
Break the goal into 2 to {MAX_TASKS} focused, non-overlapping sub-tasks. Use fewer for a narrow goal.
Give each a short unique key (t1, t2, ...), a title, and a description that makes sense on its own.
Tasks run in parallel unless linked: add a key to depends_on only when a task truly needs that
task's findings. Dependencies must not form a cycle.
Do not add a task for writing the final report; a separate writer does that."""


class PlannedTask(BaseModel):
    key: str = Field(min_length=1, max_length=20)
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=2000)
    depends_on: list[str]


class Plan(BaseModel):
    tasks: list[PlannedTask] = Field(min_length=1, max_length=MAX_TASKS)

    @model_validator(mode="after")
    def _is_dag(self) -> "Plan":
        keys = [task.key for task in self.tasks]
        if len(set(keys)) != len(keys):
            raise ValueError("Task keys must be unique")
        graph = {task.key: set(task.depends_on) for task in self.tasks}
        if any(deps - set(keys) for deps in graph.values()):
            raise ValueError("depends_on refers to an unknown task")
        try:
            TopologicalSorter(graph).prepare()  # also rejects self-dependencies
        except CycleError as exc:
            raise ValueError("Task dependencies contain a cycle") from exc
        return self


async def plan(llm: LLM, goal: str, max_tokens: int) -> list[PlannedTask]:
    result = await llm(LLMRequest(
        agent_name="planner", system=SYSTEM, prompt=f"Research goal:\n{goal}",
        max_tokens=max_tokens, effort="medium", output_model=Plan,
    ))
    assert isinstance(result.parsed, Plan)
    return result.parsed.tasks
