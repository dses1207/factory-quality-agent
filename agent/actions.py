"""Human answers to a waiting incident thread (from the CLI here, from IM buttons in production)."""

from __future__ import annotations

from langgraph.types import Command


class NotWaiting(Exception):
    pass


def waiting_for(rt, incident_id: str) -> dict | None:
    """The interrupt payload the incident thread is paused on, or None if it is not paused."""
    snap = rt.graph("incident").get_state({"configurable": {"thread_id": incident_id}})
    for task in snap.tasks:
        if task.interrupts:
            return task.interrupts[0].value
    return None


def _resume(rt, incident_id: str, expected: str, value: dict) -> dict:
    w = waiting_for(rt, incident_id)
    if not w or w["type"] != expected:
        raise NotWaiting(f"{incident_id} is waiting for {w['type'] if w else 'nothing'}, not {expected}")
    return rt.graph("incident").invoke(Command(resume=value), {"configurable": {"thread_id": incident_id}})


def ack(rt, incident_id: str, by: str) -> dict:
    return _resume(rt, incident_id, "ack", {"action": "ack", "by": by})


def false_alarm(rt, incident_id: str, by: str) -> dict:
    return _resume(rt, incident_id, "ack", {"action": "false_alarm", "by": by})


def timeout(rt, incident_id: str) -> dict:
    """Called by the escalation timer when nobody acknowledged within the severity's SLA."""
    return _resume(rt, incident_id, "ack", {"action": "timeout", "by": "timer"})


def close(rt, incident_id: str, by: str, root_cause: str, action: str,
          containment: str = "", prevention: str = "") -> dict:
    return _resume(rt, incident_id, "close", {"by": by, "root_cause": root_cause, "action": action,
                                              "containment": containment, "prevention": prevention})


def review(rt, incident_id: str, reviewer: str, approve: bool, body: str | None = None) -> dict:
    return _resume(rt, incident_id, "review",
                   {"decision": "approve" if approve else "reject", "reviewer": reviewer, "body": body})
