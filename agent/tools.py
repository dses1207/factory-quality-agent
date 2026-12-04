"""Tools the LLM can call. Each one wraps a read-only Quality API endpoint or the knowledge base.

The client is built per request with the caller's own token. The agent has no credential of
its own when answering a user, so a 403 from the API is the permission decision.
Every call is written to the audit log with the trace id the API returned.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

import httpx

from .knowledge import Knowledge
from .store import Store

# Tool specs go to every user's model, whatever that user may read. They must never name a
# machine, lot or item: an example like "e.g. B-LAM-02" leaked a plant B machine name to a
# plant A user in the real-model eval. Names come only from list_machines, which the API filters.
TOOL_SPECS = [
    {"type": "function", "function": {
        "name": "list_machines",
        "description": "List machines, their plant and measured items that the current user can read.",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "get_control_chart",
        "description": "X-bar control chart for one machine and item: recent lot means, control and spec limits, and rule violations (OOS, R1-R4, TREND).",
        "parameters": {"type": "object", "properties": {
            "machine": {"type": "string", "description": "Machine id as returned by list_machines"},
            "item": {"type": "string", "description": "Measured item as returned by list_machines for that machine"},
            "lots": {"type": "integer", "minimum": 5, "maximum": 100, "default": 30}},
            "required": ["machine", "item"]}}},
    {"type": "function", "function": {
        "name": "get_cpk_trend",
        "description": "Cpk per window of lots for one machine and item, oldest first.",
        "parameters": {"type": "object", "properties": {
            "machine": {"type": "string", "description": "Machine id as returned by list_machines"},
            "item": {"type": "string", "description": "Measured item as returned by list_machines for that machine"},
            "window": {"type": "integer", "minimum": 5, "maximum": 30, "default": 10}},
            "required": ["machine", "item"]}}},
    {"type": "function", "function": {
        "name": "get_lot",
        "description": "All measured items for one lot, with how many sigma each mean is from its center line.",
        "parameters": {"type": "object", "properties": {"lot_id": {"type": "string"}}, "required": ["lot_id"]}}},
    {"type": "function", "function": {
        "name": "search_knowledge",
        "description": "Search approved documents: out-of-control action plans (OCAP), the SPC rule glossary, and approved past incident reports.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
]


@dataclass
class ToolResult:
    name: str
    args: dict
    status: int
    data: object = None
    error: dict | None = None

    def for_llm(self) -> str:
        if self.error:
            return json.dumps({"error": self.error}, ensure_ascii=False)
        return json.dumps(self.data, ensure_ascii=False)


@dataclass
class Tools:
    """Tools for the demo Quality API. Another backend (a real SPC system) subclasses this and
    overrides `specs` and `call`; graphs only use those two plus `plants()`."""

    specs = TOOL_SPECS
    base_url: str
    token: str
    actor: str
    thread: str
    store: Store
    knowledge: Knowledge
    http: httpx.Client | None = None
    timeout: float = 10.0
    _plants: tuple[str, ...] | None = field(default=None, init=False)

    def _client(self) -> httpx.Client:
        if self.http is None:
            self.http = httpx.Client(base_url=self.base_url, timeout=self.timeout)
        return self.http

    def _get(self, name: str, path: str, params: dict, args: dict) -> ToolResult:
        started = time.monotonic()
        try:
            r = self._client().get(path, params=params, headers={"Authorization": f"Bearer {self.token}"})
            body = r.json()
            status, trace = r.status_code, r.headers.get("x-trace-id", "")
        except (httpx.HTTPError, ValueError) as exc:
            self.store.audit("", self.actor, self.thread, name, args, 0, started)
            return ToolResult(name, args, 0, error={"code": "UPSTREAM_UNAVAILABLE", "message": type(exc).__name__})
        self.store.audit(trace, self.actor, self.thread, name, args, status, started)
        if body.get("success"):
            return ToolResult(name, args, status, data=body["data"])
        return ToolResult(name, args, status, error=body.get("error"))

    def plants(self) -> tuple[str, ...]:
        """Plants this caller can read, taken from the API so permissions have one source."""
        if self._plants is None:
            res = self._get("list_machines", "/api/v1/quality/meta/machines", {"pageSize": 100}, {})
            self._plants = tuple(sorted({m["plant"] for m in res.data})) if res.data else ()
        return self._plants

    def call(self, name: str, args: dict) -> ToolResult:
        if name == "list_machines":
            return self._get(name, "/api/v1/quality/meta/machines", {"pageSize": 100}, args)
        if name == "get_control_chart":
            p = {"machine": args.get("machine"), "item": args.get("item"), "lots": args.get("lots", 30)}
            return self._get(name, "/api/v1/quality/spc/control-chart", p, args)
        if name == "get_cpk_trend":
            p = {"machine": args.get("machine"), "item": args.get("item"), "window": args.get("window", 10)}
            return self._get(name, "/api/v1/quality/spc/cpk-trend", p, args)
        if name == "get_lot":
            return self._get(name, f"/api/v1/quality/lots/{args.get('lot_id', '')}", {}, args)
        if name == "search_knowledge":
            started = time.monotonic()
            hits = self.knowledge.search(str(args.get("query", "")), self.plants())
            self.store.audit("", self.actor, self.thread, name, args, 200, started)
            return ToolResult(name, args, 200, data=hits)
        return ToolResult(name, args, 400, error={"code": "UNKNOWN_TOOL", "message": f"No tool named {name}"})
