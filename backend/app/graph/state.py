"""LangGraph run state. The database is the source of truth for tasks and sources."""

import uuid
from typing import TypedDict


class _Identity(TypedDict):
    run_id: uuid.UUID
    user_id: uuid.UUID
    goal: str


class RunState(_Identity, total=False):
    report_version: int
    report_md: str
    critic_score: float
    critic_passed: bool
    critic_feedback: str
