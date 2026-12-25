"""Centralized Tool Registry & invocation validator to prevent unregistered/hallucinated tool calls."""

from __future__ import annotations

from dataclasses import dataclass
import inspect
from typing import Any

from langchain_core.tools import BaseTool


@dataclass(frozen=True)
class ToolDispatchResult:
    """Result of validated tool lookup and execution."""

    ok: bool
    tool_name: str
    output: str
    error_code: str | None = None


class ToolRegistry:
    """Validates tool names and schemas before executing registered LangChain tools."""

    def __init__(self, tools: list[BaseTool] | None = None) -> None:
        self._tools: dict[str, BaseTool] = {}
        for t in tools or []:
            self.register(t)

    def register(self, tool_obj: BaseTool) -> None:
        name = str(getattr(tool_obj, "name", "") or "").strip()
        if not name:
            raise ValueError("Tool must have a non-empty name.")
        self._tools[name] = tool_obj

    def list_names(self) -> list[str]:
        return sorted(self._tools.keys())

    def has_tool(self, name: str) -> bool:
        return (name or "").strip() in self._tools

    def get(self, name: str) -> BaseTool | None:
        return self._tools.get((name or "").strip())

    def validate_call(self, tool_name: str, args: dict[str, Any] | None) -> tuple[bool, str]:
        """Verify tool_name exists in registry and args pass strict schema/signature validation."""
        cleaned_name = (tool_name or "").strip()
        tool_obj = self._tools.get(cleaned_name)
        if tool_obj is None:
            return (
                False,
                f"Tool '{tool_name}' không tồn tại trong registry (registered={self.list_names()}).",
            )
        if not isinstance(args, dict):
            return False, f"Tham số cho tool '{cleaned_name}' không hợp lệ."

        schema = getattr(tool_obj, "args_schema", None)
        if schema is not None:
            try:
                if hasattr(schema, "model_validate"):
                    schema.model_validate(args)
                elif hasattr(schema, "parse_obj"):
                    schema.parse_obj(args)
                else:
                    return False, f"Schema cho tool '{cleaned_name}' không hỗ trợ kiểm tra hợp lệ."
            except Exception as exc:
                return False, f"Tham số cho tool '{cleaned_name}' không khớp schema: {exc}"
        else:
            # Fallback fail-closed check against callable signature when args_schema is missing
            fn = getattr(tool_obj, "func", None)
            if callable(fn):
                sig = inspect.signature(fn)
                try:
                    bound = sig.bind(**args)
                except TypeError as exc:
                    return False, f"Tham số cho tool '{cleaned_name}' không hợp lệ: {exc}"
                for p_name, p_val in bound.arguments.items():
                    param = sig.parameters.get(p_name)
                    if param is None or param.annotation is inspect.Parameter.empty or p_val is None:
                        continue
                    ann = param.annotation
                    ann_name = ann.__name__ if isinstance(ann, type) else str(ann).strip()
                    if ann_name == "int" and (isinstance(p_val, bool) or not isinstance(p_val, int)):
                        return False, f"Tham số '{p_name}' của tool '{cleaned_name}' phải là số nguyên."
                    if ann_name == "float" and (isinstance(p_val, bool) or not isinstance(p_val, (int, float))):
                        return False, f"Tham số '{p_name}' của tool '{cleaned_name}' phải là số."
                    if ann_name == "bool" and not isinstance(p_val, bool):
                        return False, f"Tham số '{p_name}' của tool '{cleaned_name}' phải là boolean."
                    if ann_name == "str" and not isinstance(p_val, str):
                        return False, f"Tham số '{p_name}' của tool '{cleaned_name}' phải là chuỗi."
        return True, ""

    def execute(self, tool_name: str, args: dict[str, Any] | None) -> ToolDispatchResult:
        """Validate tool existence & schema before invoking; reject business errors (LỖI:)."""
        ok, err = self.validate_call(tool_name, args)
        if not ok:
            return ToolDispatchResult(
                ok=False,
                tool_name=tool_name,
                output=f"LỖI: {err}",
                error_code="tool_use_failed",
            )
        tool_obj = self._tools[(tool_name or "").strip()]
        try:
            out = str(tool_obj.invoke(dict(args or {})))
        except Exception as exc:
            return ToolDispatchResult(
                ok=False,
                tool_name=tool_obj.name,
                output=f"LỖI HỆ THỐNG: {exc}",
                error_code="tool_execution_error",
            )
        if out.strip().casefold().startswith("lỗi"):
            return ToolDispatchResult(
                ok=False,
                tool_name=tool_obj.name,
                output=out,
                error_code="business_validation_error",
            )
        return ToolDispatchResult(ok=True, tool_name=tool_obj.name, output=out)
