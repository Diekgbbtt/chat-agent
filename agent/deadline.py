"""When the current message must be answered by; the bot sets it, slow steps (the LLM) check it."""

from contextvars import ContextVar
from typing import Optional

DEADLINE: ContextVar[Optional[float]] = ContextVar("deadline", default=None)  # time.monotonic() value
