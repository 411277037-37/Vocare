"""Shared structured results for Agent tools."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class ToolResult:
    """A tool outcome that the Final LLM cannot confuse with a successful action."""

    tool: str
    success: bool
    message: str
    error: str | None = None
    data: dict[str, Any] = field(default_factory=dict)
    # True when `message` is the complete reply the user must hear, built from
    # the committed data itself. The Final LLM is then skipped: asked to
    # paraphrase a committed action it can restate the wrong time or try to
    # call the tool again (both observed on real hardware).
    final: bool = False

    def __post_init__(self) -> None:
        if not self.tool.strip():
            raise ValueError("tool cannot be blank")
        if not self.message.strip():
            raise ValueError("message cannot be blank")
        if self.success and self.error is not None:
            raise ValueError("A successful tool result cannot contain an error")
        if not self.success and not self.error:
            raise ValueError("A failed tool result must contain an error code")

    @property
    def status(self) -> str:
        return "success" if self.success else "failed"

    def to_dict(self) -> dict[str, Any]:
        """Expose tool-specific fields at top level for logging and LLM context."""
        result: dict[str, Any] = {
            "success": self.success,
            "tool": self.tool,
            "message": self.message,
        }
        if self.error is not None:
            result["error"] = self.error
        for key, value in self.data.items():
            if key not in result:
                result[key] = value
        return result
