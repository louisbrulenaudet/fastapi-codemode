import asyncio
from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from inspect import iscoroutinefunction

from anyio import CancelScope
from pydantic import ValidationError


@dataclass(slots=True)
class _Calls:
    pending: set[asyncio.Task[object]] = field(default_factory=set)
    closed: bool = False

    def track_current(self) -> None:
        """Reject streamed calls that start after feed_run has returned."""
        if self.closed:
            raise asyncio.CancelledError

        task = asyncio.current_task()
        if task is not None:
            self.pending.add(task)
            task.add_done_callback(self.pending.discard)


_calls = ContextVar[_Calls | None]("tool_calls", default=None)


@asynccontextmanager
async def tool_scope() -> AsyncGenerator[None]:
    """Cancel and drain only the host calls belonging to this Monty execution."""
    calls = _Calls()
    token = _calls.set(calls)
    try:
        yield
    finally:
        calls.closed = True
        _calls.reset(token)
        if calls.pending:
            for task in calls.pending:
                task.cancel()
            with CancelScope(shield=True):
                await asyncio.gather(*calls.pending, return_exceptions=True)


@contextmanager
def _tool_errors(name: str) -> Generator[None]:
    """Hide host exceptions before sandbox code can catch and inspect them."""
    try:
        yield
    except ValidationError:
        raise ValueError(f"{name} validation error. Check its schema.") from None
    except Exception:  # noqa: BLE001 - Only a safe message may cross into Monty.
        raise RuntimeError(f"{name} failed.") from None


def host_callback[**P](name: str, fn: Callable[P, object]) -> Callable[P, object]:
    """Preserve coroutine functions so Monty can schedule them on the host loop."""
    if iscoroutinefunction(fn):

        @wraps(fn)
        async def call_async(*args: P.args, **kwargs: P.kwargs) -> object:
            calls = _calls.get()
            if calls is not None:
                calls.track_current()

            with _tool_errors(name):
                return await fn(*args, **kwargs)

        return call_async

    @wraps(fn)
    def call(*args: P.args, **kwargs: P.kwargs) -> object:
        with _tool_errors(name):
            return fn(*args, **kwargs)

    return call
