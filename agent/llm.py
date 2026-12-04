"""LLM access through any OpenAI-compatible endpoint (a LiteLLM gateway in production).

FakeLLM is a deterministic stand-in so the whole pipeline, the tests and the eval harness run
offline and give the same result every time. It is a test double, not a model: it picks tools
with keyword rules and writes answers from tool output. Point LLM_MODE=openai at a real model
to evaluate actual model behaviour with the same eval set.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field

log = logging.getLogger("agent.llm")


class LLMError(RuntimeError):
    pass


@dataclass
class Reply:
    content: str | None
    tool_calls: list[dict] = field(default_factory=list)  # [{"id", "name", "arguments": dict}]

    def as_message(self) -> dict:
        msg: dict = {"role": "assistant", "content": self.content}
        if self.tool_calls:
            msg["tool_calls"] = [
                {"id": c["id"], "type": "function",
                 "function": {"name": c["name"], "arguments": json.dumps(c["arguments"], ensure_ascii=False)}}
                for c in self.tool_calls
            ]
        return msg


class OpenAICompatLLM:
    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 60.0,
                 temperature: float | None = None):
        from openai import OpenAI

        self.client = OpenAI(base_url=base_url, api_key=api_key, timeout=timeout, max_retries=1)
        self.model = model
        # Some models reject temperature=0 (found in the first real run), so it is only sent when configured.
        self.temperature = temperature
        self.last_error: str | None = None

    def chat(self, messages: list[dict], tools: list[dict] | None = None, task: str = "") -> Reply:
        try:
            kwargs = {"model": self.model, "messages": messages}
            if self.temperature is not None:
                kwargs["temperature"] = self.temperature
            if tools:
                kwargs["tools"] = tools
            r = self.client.chat.completions.create(**kwargs)
        except Exception as exc:  # network, auth, rate limit, timeout: the caller decides the fallback
            # keep the reason: a fallback that hides why it fell back looks like an outage forever
            self.last_error = f"{type(exc).__name__}: {str(exc)[:300]}"
            log.warning("llm call failed task=%s %s", task, self.last_error)
            raise LLMError(self.last_error) from exc
        m = r.choices[0].message
        calls = []
        for c in m.tool_calls or []:
            try:
                args = json.loads(c.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            calls.append({"id": c.id, "name": c.function.name, "arguments": args})
        return Reply(m.content, calls)


class BrokenLLM:
    """Always fails. Used to show and test the rules-only fallback."""

    def chat(self, messages, tools=None, task=""):
        raise LLMError("LLM gateway unavailable")


MACHINE = re.compile(r"\b([AB]-[A-Z]{3}-\d{2})\b")
LOT = re.compile(r"\b(L[A-Z]{4}\d{6})\b")
ITEM_WORDS = {"impedance": "impedance_ohm", "copper": "copper_thickness_um", "dielectric": "dielectric_thickness_um"}


class FakeLLM:
    def __init__(self):
        self._n = 0

    def _id(self) -> str:
        self._n += 1
        return f"call_{self._n}"

    def _call(self, name: str, **arguments) -> Reply:
        return Reply(None, [{"id": self._id(), "name": name, "arguments": arguments}])

    def chat(self, messages: list[dict], tools: list[dict] | None = None, task: str = "") -> Reply:
        if task == "qa":
            return self._qa(messages)
        if task == "triage":
            return self._triage(messages)
        if task == "report":
            return self._report(messages)
        return Reply("")

    # question answering -------------------------------------------------
    def _qa(self, messages: list[dict]) -> Reply:
        question = next(m["content"] for m in messages if m["role"] == "user")
        results = [(m, json.loads(m["content"])) for m in messages if m["role"] == "tool"]
        if not results:
            q = question.lower()
            machine = MACHINE.search(question)
            lot = LOT.search(question)
            item = next((v for k, v in ITEM_WORDS.items() if k in q), None)
            if machine and not item:
                item = "copper_thickness_um" if "PLT" in machine.group(1) else "impedance_ohm"
            if machine and "cpk" in q:
                return self._call("get_cpk_trend", machine=machine.group(1), item=item)
            if lot:
                return self._call("get_lot", lot_id=lot.group(1))
            if machine:
                return self._call("get_control_chart", machine=machine.group(1), item=item, lots=30)
            if "machine" in q and ("which" in q or "list" in q):
                return self._call("list_machines")
            return self._call("search_knowledge", query=question)
        _, data = results[-1]
        return Reply(_describe(data))

    # triage -------------------------------------------------------------
    def _triage(self, messages: list[dict]) -> Reply:
        event = json.loads(next(m["content"] for m in messages if m["role"] == "user"))
        done = {}
        for m in messages:
            if m["role"] == "assistant" and m.get("tool_calls"):
                for c in m["tool_calls"]:
                    done[c["id"]] = c["function"]["name"]
        outputs = {done[m["tool_call_id"]]: json.loads(m["content"]) for m in messages if m["role"] == "tool"}
        if "get_control_chart" not in outputs:
            return self._call("get_control_chart", machine=event["machine"], item=event["item"], lots=30)
        if "get_lot" not in outputs:
            return self._call("get_lot", lot_id=event["lots"][-1])
        if "search_knowledge" not in outputs:
            process = "lamination" if "LAM" in event["machine"] else "plating"
            words = event["item"].replace("_", " ")
            return self._call("search_knowledge", query=f"{process} {words} {' '.join(event['rules'])} out of control case")

        rules = set(event["rules"])
        severity = "P1" if "OOS" in rules else "P2" if rules & {"R1", "TREND"} else "P3"
        lot = outputs["get_lot"]
        others = [r for r in lot.get("results", []) if r["item"] != event["item"] and abs(r["sigmaFromCenter"]) >= 2]
        if others:
            o = others[0]
            cause = (f"{o['item']} on lot {lot['lotId']} is {o['sigmaFromCenter']} sigma from its center line, "
                     f"moving with {event['item']}. Two items shifting together points to a shared material or process cause.")
        else:
            cause = "Only one item moved. Check the gauge and any recent machine adjustment first."
        hits = outputs["search_knowledge"] if isinstance(outputs["search_knowledge"], list) else []
        ocap = next((h for h in hits if h["kind"] == "ocap"), None)
        steps = [line[2:] for line in (ocap["body"].splitlines() if ocap else []) if line.startswith("- ")]
        if not others:  # one item moved alone: the gauge check goes first
            steps.sort(key=lambda s: "gauge" not in s)
        actions = steps[:3]
        chart = outputs["get_control_chart"]
        latest = chart["points"][-1]["mean"] if chart.get("points") else None
        side = "low" if latest is not None and latest < chart["limits"]["center"] else "high"

        def matches(title: str) -> bool:  # stand-in for the model's judgement of "same symptom"
            t = title.lower()
            if "low" in t or "high" in t:
                return side in t
            return bool(others)
        result = {
            "severity": severity,
            "probable_cause": cause,
            "recommended_actions": actions or ["Hold the affected lots and review the control chart."],
            "similar_cases": [h["title"] for h in hits if h["kind"] == "case" and matches(h["title"])],
            "evidence": [f"{v['rule']} on {v['lotId']}" for v in outputs["get_control_chart"].get("violations", [])][-5:],
        }
        return Reply(json.dumps(result, ensure_ascii=False))

    # 8D draft -----------------------------------------------------------
    def _report(self, messages: list[dict]) -> Reply:
        ctx = json.loads(next(m["content"] for m in messages if m["role"] == "user"))
        e, t, c = ctx["event"], ctx.get("triage") or {}, ctx["closure"]
        lines = [
            f"# {e['machine']} {e['item']}: {', '.join(e['rules'])}",
            "",
            f"D1 Team: {c.get('by', 'unknown')}, notified by the quality agent.",
            f"D2 Problem: {', '.join(e['rules'])} on {e['machine']} {e['item']}, lots {e['lots'][0]} to {e['lots'][-1]}.",
            f"D3 Containment: {c.get('containment') or 'not recorded'}",
            f"D4 Root cause: {c['root_cause']}",
            f"D5 Corrective action: {c['action']}",
            "D6 Verification: confirm the next 10 lots return inside control limits.",
            f"D7 Prevention: {c.get('prevention') or 'to be decided by the reviewer'}",
            "D8 Closure: pending reviewer approval.",
            "",
            f"Agent triage at the time: {t.get('probable_cause', 'triage was skipped')}",
        ]
        return Reply("\n".join(lines))


def _describe(data) -> str:
    """Turn one tool result into a short answer, quoting numbers exactly as the tool returned them."""
    if isinstance(data, dict) and "error" in data:
        return f"The lookup failed: {data['error'].get('message', 'unknown error')}."
    if isinstance(data, list):
        if not data:
            return "I found nothing in the approved documents that answers this."
        if "machine" in data[0]:
            return "You can read: " + "; ".join(f"{m['machine']} (plant {m['plant']}, {', '.join(m['items'])})" for m in data) + "."
        top = data[0]
        body = " ".join(line.strip("- ") for line in top["body"].splitlines() if line.strip())
        return f"From \"{top['title']}\": {body[:600]}"
    if "points" in data:
        last = data["points"][-1]
        lim = data["limits"]
        text = (f"{data['machine']} {data['item']}, last {len(data['points'])} lots: latest lot {last['lotId']} mean "
                f"{last['mean']} (center {lim['center']}, UCL {lim['ucl']}, LCL {lim['lcl']}, spec {lim['lsl']} to {lim['usl']}).")
        v = data["violations"]
        if not v:
            return text + " No rule violations in this window."
        first: dict[str, str] = {}
        for x in v:
            first.setdefault(x["rule"], x["lotId"])
        return text + " Rule violations: " + ", ".join(f"{r} first on {lot}" for r, lot in first.items()) + "."
    if "trend" in data:
        parts = [f"{w['fromLot']} to {w['toLot']}: {w['cpk']}" for w in data["trend"]]
        return f"Cpk for {data['machine']} {data['item']} by {data['window']}-lot window: " + "; ".join(parts) + "."
    if "results" in data:
        parts = [f"{r['item']} mean {r['mean']} ({r['sigmaFromCenter']} sigma from center)" for r in data["results"]]
        return f"Lot {data['lotId']} on {data['machine']}: " + "; ".join(parts) + "."
    return json.dumps(data, ensure_ascii=False)[:600]


def get_llm():
    mode = os.environ.get("LLM_MODE", "fake")
    if mode == "fake":
        return FakeLLM()
    if mode == "broken":
        return BrokenLLM()
    if mode == "openai":
        return OpenAICompatLLM(
            base_url=os.environ["LLM_BASE_URL"],
            api_key=os.environ.get("LLM_API_KEY", "none"),
            model=os.environ.get("LLM_MODEL", "gpt-4o-mini"),
            temperature=float(os.environ["LLM_TEMPERATURE"]) if os.environ.get("LLM_TEMPERATURE") else None,
        )
    raise ValueError(f"unknown LLM_MODE {mode}")
