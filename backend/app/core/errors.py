"""Domain errors that stop an agent run."""

import uuid
from decimal import Decimal


class RunHaltedError(Exception):
    """Base class for guard conditions. Never retry or fall back on these."""

    code = "run_halted"

    def __init__(self, run_id: uuid.UUID, message: str) -> None:
        super().__init__(message)
        self.run_id = run_id
        self.message = message


class BudgetExceededError(RunHaltedError):
    code = "budget_exceeded"

    def __init__(self, run_id: uuid.UUID, cost_usd: Decimal, budget_usd: Decimal) -> None:
        if cost_usd >= budget_usd:
            message = f"Budget exhausted: spent ${cost_usd} of ${budget_usd}"
        else:
            message = f"Next call may not fit: spent ${cost_usd} of ${budget_usd}"
        super().__init__(run_id, message)
        self.cost_usd = cost_usd
        self.budget_usd = budget_usd


class StepLimitError(RunHaltedError):
    code = "step_limit_reached"

    def __init__(self, run_id: uuid.UUID, steps_used: int, max_steps: int) -> None:
        super().__init__(run_id, f"Step limit reached: {steps_used} of {max_steps}")
        self.steps_used = steps_used
        self.max_steps = max_steps


class RunCancelledError(RunHaltedError):
    code = "run_cancelled"

    def __init__(self, run_id: uuid.UUID) -> None:
        super().__init__(run_id, "Run was cancelled")


class LLMError(Exception):
    """A model call could not produce a usable result."""


class LLMOutputError(LLMError):
    """The response did not match the expected format. Safe to retry."""


class LLMTruncatedError(LLMError):
    """The response hit max_tokens. Repeating the same request is unlikely to help."""


class LLMRefusalError(LLMError):
    """The model declined. Not retried or sent to the fallback model."""


class ToolError(Exception):
    """A search or page fetch failed."""
