"""Translate boundary failures without retaining raw exceptions or validation details."""

from collections.abc import Callable
from functools import wraps
from typing import ParamSpec, TypeVar

P = ParamSpec("P")
T = TypeVar("T")


class AnchoraError(Exception):
    def __init__(self, code: str, stage: str, *, limit: str | None = None):
        self.code = code
        self.stage = stage
        self.retryable = False
        self.safe_context = {"limit": limit} if limit else {}
        super().__init__(f"{stage}: {code}")


def boundary(stage: str, default: str = "INVALID_INPUT"):
    def decorate(fn: Callable[P, T]) -> Callable[P, T]:
        @wraps(fn)
        def protected(*args: P.args, **kwargs: P.kwargs) -> T:
            try:
                return fn(*args, **kwargs)
            except AnchoraError as error:
                code = error.code
                limit = error.safe_context.get("limit")
            except Exception:  # noqa: BLE001 - never pass third-party exception details across this boundary
                code, limit = default, None
            # Raise outside the handler. "from None" alone retains __context__.
            raise AnchoraError(code, stage, limit=limit)

        return protected

    return decorate


def check_limit(value: int, maximum: int, name: str) -> None:
    if value > maximum:
        raise AnchoraError("LIMIT_EXCEEDED", "limits", limit=name)
