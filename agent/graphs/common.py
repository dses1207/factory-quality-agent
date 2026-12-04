"""Shared tool-calling loop used inside graph nodes."""

from __future__ import annotations

import json
import re

from ..llm import LLMError, Reply
from ..tools import TOOL_SPECS, ToolResult, Tools


def tool_loop(llm, messages: list[dict], tools: Tools, task: str, max_steps: int = 6) -> tuple[Reply, list[ToolResult]]:
    """Let the model call tools until it answers. Raises LLMError if the model fails or never stops."""
    results: list[ToolResult] = []
    for _ in range(max_steps):
        reply = llm.chat(messages, tools=TOOL_SPECS, task=task)
        messages.append(reply.as_message())
        if not reply.tool_calls:
            return reply, results
        for call in reply.tool_calls:
            res = tools.call(call["name"], call["arguments"])
            results.append(res)
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": res.for_llm()})
    raise LLMError(f"no final answer after {max_steps} steps")


def parse_json_object(text: str | None) -> dict:
    if not text:
        raise ValueError("empty reply")
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in reply")
    return json.loads(text[start : end + 1])
