import json

from agent import actions
from agent.graphs.patrol import run_patrol
from quality_api import data


def test_first_scan_sets_baseline_without_alerting_history(env):
    out = run_patrol(env.rt)
    assert out["baseline_keys"] and out["started"] == []
    assert run_patrol(env.rt)["started"] == []  # nothing new, nothing sent
    assert env.rt.store.notifications() == []


def test_drift_becomes_one_incident_per_machine(env):
    run_patrol(env.rt)
    data.simulate(env.db, "drift")
    out = run_patrol(env.rt)
    assert len(out["started"]) == 1  # impedance and dielectric thickness, one page
    inc = env.rt.store.incident(out["started"][0])
    assert inc["machine"] == "B-LAM-02" and inc["severity"] == "P2" and inc["status"] == "notified"
    state = env.rt.graph("incident").get_state({"configurable": {"thread_id": inc["id"]}}).values
    assert state["event"]["related"][0]["item"] in ("impedance_ohm", "dielectric_thickness_um")
    recipients = {n["recipient"] for n in env.rt.store.notifications(inc["id"])}
    assert recipients == {"b-shift-lead@example.com", "b-process-engineer@example.com"}
    assert "prepreg" in env.rt.store.notifications(inc["id"])[0]["text"]  # OCAP + past case reached the alert


def test_new_violations_merge_into_the_open_incident(env):
    run_patrol(env.rt)
    data.simulate(env.db, "drift")
    first = run_patrol(env.rt)["started"][0]
    data.simulate(env.db, "drift")
    out = run_patrol(env.rt)
    assert out["started"] == [] and out["merged"] == [first]


def test_oos_is_p1(env):
    run_patrol(env.rt)
    data.simulate(env.db, "oos")
    inc = env.rt.store.incident(run_patrol(env.rt)["started"][0])
    assert inc["severity"] == "P1" and "OOS" in json.loads(inc["rules"])


def test_timeout_escalates_to_next_level(env):
    run_patrol(env.rt)
    data.simulate(env.db, "oos")
    iid = run_patrol(env.rt)["started"][0]
    actions.timeout(env.rt, iid)
    esc = [n for n in env.rt.store.notifications(iid) if n["kind"] == "escalation"]
    assert [n["recipient"] for n in esc] == ["a-quality-manager@example.com"]
    assert actions.waiting_for(env.rt, iid)["type"] == "ack"


def test_full_loop_draft_is_not_searchable_until_approved(env):
    run_patrol(env.rt)
    data.simulate(env.db, "oos")
    iid = run_patrol(env.rt)["started"][0]
    actions.ack(env.rt, iid, "alice")
    actions.close(env.rt, iid, "alice", "Anode depletion in cells 3 and 4", "Replaced anodes")
    doc_id = actions.waiting_for(env.rt, iid)["doc_id"]
    assert env.rt.knowledge.get(doc_id)["status"] == "draft"
    assert doc_id not in [h["id"] for h in env.rt.knowledge.search("anode depletion copper", ["A"], limit=10)]
    actions.review(env.rt, iid, "a-process-engineer", approve=True, body="Edited by reviewer: anode depletion.")
    assert doc_id in [h["id"] for h in env.rt.knowledge.search("anode depletion copper", ["A"], limit=10)]
    assert doc_id not in [h["id"] for h in env.rt.knowledge.search("anode depletion copper", ["B"], limit=10)]
    doc = env.rt.knowledge.get(doc_id)
    assert doc["body"].startswith("Edited by reviewer") and doc["draft_body"] != doc["body"]  # diff kept for eval
    assert env.rt.store.incident(iid)["status"] == "closed"


def test_rejected_draft_never_becomes_searchable(env):
    run_patrol(env.rt)
    data.simulate(env.db, "oos")
    iid = run_patrol(env.rt)["started"][0]
    actions.ack(env.rt, iid, "alice")
    actions.close(env.rt, iid, "alice", "Unknown", "Monitoring")
    doc_id = actions.waiting_for(env.rt, iid)["doc_id"]
    actions.review(env.rt, iid, "a-process-engineer", approve=False)
    assert env.rt.knowledge.get(doc_id)["status"] == "rejected"
    assert doc_id not in [h["id"] for h in env.rt.knowledge.search("unknown monitoring copper", ["A"], limit=10)]


def test_false_alarm_is_recorded(env):
    run_patrol(env.rt)
    data.simulate(env.db, "drift")
    iid = run_patrol(env.rt)["started"][0]
    actions.false_alarm(env.rt, iid, "bob")
    assert env.rt.store.incident(iid)["status"] == "false_alarm"
    assert actions.waiting_for(env.rt, iid) is None


def test_waiting_thread_survives_a_restart(env):
    run_patrol(env.rt)
    data.simulate(env.db, "oos")
    iid = run_patrol(env.rt)["started"][0]
    sent = len(env.rt.store.notifications(iid))
    rt2 = env.restart()
    assert actions.waiting_for(rt2, iid)["type"] == "ack"
    actions.ack(rt2, iid, "alice")
    assert len(rt2.store.notifications(iid)) == sent  # resuming did not re-send the alert


def test_wrong_action_is_refused(env):
    run_patrol(env.rt)
    data.simulate(env.db, "oos")
    iid = run_patrol(env.rt)["started"][0]
    try:
        actions.review(env.rt, iid, "x", approve=True)
    except actions.NotWaiting:
        return
    raise AssertionError("review accepted while waiting for ack")
