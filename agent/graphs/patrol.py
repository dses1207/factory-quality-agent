"""Patrol graph: runs on a schedule (every 5 minutes in production).

fetch -> detect -> dedupe -> dispatch

No LLM here. Detection is the SPC rule result returned by the Quality API, so the agent and the
chart screen always agree. dispatch starts one incident thread per new event; each thread runs
until its first interrupt (waiting for acknowledgement) or ends in the daily digest.
"""

from __future__ import annotations

import uuid
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from spc.rules import SEVERITY_ORDER, severity_floor


class PatrolState(TypedDict, total=False):
    run_id: str
    charts: list[dict]
    failures: list[dict]
    events: list[dict]
    merged: list[str]
    started: list[str]
    baseline_keys: list[str]
    marks: dict


def build(rt):
    store = rt.store

    def fetch(state: PatrolState) -> dict:
        tools = rt.tools(rt.patrol_token, "patrol-bot", state["run_id"])
        machines = tools.call("list_machines", {})
        if machines.error:
            return {"charts": [], "failures": [{"what": "list_machines", "status": machines.status}]}
        charts, failures = [], []
        for m in machines.data:
            for item in m["items"]:
                res = tools.call("get_control_chart", {"machine": m["machine"], "item": item, "lots": 100})
                if res.error:
                    failures.append({"what": f"{m['machine']} {item}", "status": res.status})
                else:
                    charts.append(res.data)
        return {"charts": charts, "failures": failures}

    def detect(state: PatrolState) -> dict:
        events, baseline, marks = [], [], {}
        for c in state["charts"]:
            key = f"{c['machine']}|{c['item']}"
            seq_of = {p["lotId"]: p["seq"] for p in c["points"]}
            latest = max(seq_of.values())
            mark = store.watermark(key)
            marks[key] = latest
            if mark is None:  # first run: learn where "now" is, do not alert on history
                baseline.append(key)
                continue
            new = [v for v in c["violations"] if seq_of[v["lotId"]] > mark]
            if new:
                lots = sorted({v["lotId"] for v in new}, key=seq_of.get)
                events.append({"key": c["machine"], "plant": c["plant"], "machine": c["machine"], "item": c["item"],
                               "rules": sorted({v["rule"] for v in new}), "lots": lots,
                               "details": [f"{v['rule']} on {v['lotId']}: {v['detail']}" for v in new][-10:]})
        return {"events": _group_by_machine(events), "baseline_keys": baseline, "marks": marks}

    def dedupe(state: PatrolState) -> dict:
        fresh, merged = [], []
        for e in state["events"]:
            open_inc = store.open_incident_for(e["key"])
            if open_inc:
                # same machine still open: update it instead of paging people again
                store.merge_into(open_inc["id"], e)
                store.notify(open_inc["id"], "(thread update)", 0, "update",
                             f"More violations on the open incident: {', '.join(e['rules'])} on {', '.join(e['lots'])}")
                merged.append(open_inc["id"])
            else:
                fresh.append(e)
        return {"events": fresh, "merged": merged}

    def dispatch(state: PatrolState) -> dict:
        started = []
        for f in state.get("failures", []):
            store.notify("SYSTEM", rt.owners["system_owner"], 0, "system",
                         f"Patrol could not read {f['what']} (status {f['status']}). Detection is blind for it until fixed.")
        incident = rt.graph("incident")
        for e in state["events"]:
            iid = store.create_incident(e)
            incident.invoke({"incident_id": iid, "event": e}, {"configurable": {"thread_id": iid}})
            started.append(iid)
        # move the watermark only after every event has an incident, so a crash re-detects instead of losing alerts
        for key, seq in state.get("marks", {}).items():
            store.set_watermark(key, seq)
        return {"started": started}

    g = StateGraph(PatrolState)
    g.add_node("fetch", fetch)
    g.add_node("detect", detect)
    g.add_node("dedupe", dedupe)
    g.add_node("dispatch", dispatch)
    g.add_edge(START, "fetch")
    g.add_edge("fetch", "detect")
    g.add_edge("detect", "dedupe")
    g.add_edge("dedupe", "dispatch")
    g.add_edge("dispatch", END)
    return g.compile(checkpointer=rt.checkpointer)


def _group_by_machine(events: list[dict]) -> list[dict]:
    """One incident per machine per scan. The item with the most severe rules leads;
    other items on the same machine ride along as related evidence instead of a second page."""
    by_machine: dict[str, list[dict]] = {}
    for e in events:
        by_machine.setdefault(e["machine"], []).append(e)
    out = []
    for group in by_machine.values():
        group.sort(key=lambda e: (SEVERITY_ORDER[severity_floor(e["rules"])], -len(e["rules"])))
        lead = dict(group[0])
        lead["related"] = [{"item": e["item"], "rules": e["rules"], "lots": e["lots"]} for e in group[1:]]
        out.append(lead)
    return out


def run_patrol(rt) -> dict:
    run_id = "patrol-" + uuid.uuid4().hex[:8]
    return rt.graph("patrol").invoke({"run_id": run_id}, {"configurable": {"thread_id": run_id}})
