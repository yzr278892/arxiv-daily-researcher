"""One request budget shared by nested retries within a paper stage."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any


class LLMRequestBudgetExceeded(RuntimeError):
    """The current stage has used its bounded provider request allowance."""


@dataclass
class RequestBudget:
    maximum: int
    used: int = 0


_CURRENT_BUDGET: ContextVar[RequestBudget | None] = ContextVar("llm_request_budget", default=None)


@contextmanager
def llm_request_budget(maximum: int, *, cap_nested: bool = False):
    """Share an existing budget, optionally limiting calls in a nested step."""
    current = _CURRENT_BUDGET.get()
    if current is not None:
        if not cap_nested:
            yield current
            return
        stage_maximum = current.maximum
        current.maximum = min(stage_maximum, current.used + max(1, int(maximum)))
        try:
            yield current
        finally:
            current.maximum = stage_maximum
        return
    budget = RequestBudget(max(1, int(maximum)))
    token = _CURRENT_BUDGET.set(budget)
    try:
        yield budget
    finally:
        _CURRENT_BUDGET.reset(token)


def request_budget_exhausted() -> bool:
    budget = _CURRENT_BUDGET.get()
    return budget is not None and budget.used >= budget.maximum


def client_for_budgeted_request(client: Any) -> Any:
    """Charge every provider call, including parameter/endpoint negotiation."""
    budget = _CURRENT_BUDGET.get()
    if budget is None:
        return client
    if budget.used >= budget.maximum:
        raise LLMRequestBudgetExceeded(f"LLM 请求已达到本阶段的 {budget.maximum} 次上限。")
    budget.used += 1
    # OpenAI copies share the HTTP transport. Per-call options avoid changing
    # a shared client's retries during concurrent requests. The application
    # retry loop owns the budget; SDK retries must not multiply its requests.
    if isinstance(getattr(client, "max_retries", None), int) and client.max_retries > 0:
        copy = getattr(client, "with_options", None)
        if callable(copy):
            return copy(max_retries=0)
    return client
