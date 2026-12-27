from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


class ModelClient(Protocol):
    def invoke(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        ...


@dataclass(slots=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]


class ToolExecutor(Protocol):
    def execute(self, name: str, arguments: dict[str, Any]) -> Any:
        ...


class MinimalAgentLoop:
    """A deliberately small tool-calling loop.

    The loop never parses Thought/Action text. It only checks whether the
    model emitted structured tool calls.
    """

    def __init__(self, model: ModelClient, tools: list[ToolSpec], executor: ToolExecutor, system_prompt: str) -> None:
        self.model = model
        self.tools = tools
        self.executor = executor
        self.system_prompt = system_prompt

    def run(self, user_message: str, history: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        messages = history[:] if history else []
        if not messages:
            messages.append({"role": "system", "content": self.system_prompt})
        messages.append({"role": "user", "content": user_message})
        tool_schemas = [
            {"name": t.name, "description": t.description, "input_schema": t.input_schema}
            for t in self.tools
        ]
        while True:
            response = self.model.invoke(messages, tool_schemas)
            messages.append({"role": "assistant", "content": response.get("content"), "tool_calls": response.get("tool_calls", [])})
            tool_calls = response.get("tool_calls", [])
            if not tool_calls:
                return messages
            tool_results = []
            for call in tool_calls:
                result = self.executor.execute(call["name"], call.get("arguments", {}))
                tool_results.append({
                    "tool_use_id": call.get("id"),
                    "name": call["name"],
                    "content": result,
                })
            messages.append({"role": "tool", "content": tool_results})
