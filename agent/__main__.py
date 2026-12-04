"""Command line for the agent service. In production these are a scheduler, IM buttons and a chat box."""

from __future__ import annotations

import argparse
import json
import sys
import time

from . import actions
from .graphs.patrol import run_patrol
from .graphs.qa import ask
from .runtime import make_runtime


def _token(user: str) -> str:
    return f"tok-{user}"  # demo identities; production passes the SSO token through


def cmd_patrol(rt, a):
    while True:
        out = run_patrol(rt)
        if out.get("baseline_keys"):
            print(f"baseline set for {len(out['baseline_keys'])} charts (history is not alerted)")
        for iid in out.get("started", []):
            inc = rt.store.incident(iid)
            print(f"new incident {iid} [{inc['severity']}] {inc['machine']} {inc['item']} -> {inc['status']}")
        for iid in out.get("merged", []):
            print(f"merged new violations into open incident {iid}")
        for f in out.get("failures", []):
            print(f"SYSTEM: could not read {f['what']} (status {f['status']}); system owner notified")
        if not any(out.get(k) for k in ("started", "merged", "baseline_keys", "failures")):
            print("patrol: nothing new")
        if not a.every:
            return
        time.sleep(a.every)


def cmd_inbox(rt, a):
    for n in rt.store.notifications():
        print(f"--- #{n['id']} {n['created_at']} to {n['recipient']} ({n['kind']}, level {n['level']})"
              f"{' ACKED' if n['acked_at'] else ''}")
        print(n["text"])


def cmd_incidents(rt, a):
    for i in rt.store.incidents():
        w = actions.waiting_for(rt, i["id"])
        print(f"{i['id']}  {i['severity'] or '-':3} {i['status']:13} {i['machine']} {i['item']}  "
              f"rules={','.join(json.loads(i['rules']))}  waiting_for={w['type'] if w else '-'}")


def cmd_show(rt, a):
    snap = rt.graph("incident").get_state({"configurable": {"thread_id": a.incident}})
    print(json.dumps({k: v for k, v in snap.values.items()}, indent=2, ensure_ascii=False))
    print("waiting_for:", actions.waiting_for(rt, a.incident))
    if snap.values.get("doc_id"):
        print("\n--- report ---\n" + rt.knowledge.get(snap.values["doc_id"])["body"])


def cmd_ask(rt, a):
    out = ask(rt, _token(a.user), a.user, a.question)
    print(out["answer"])
    if out["sources"]:
        print("sources: " + " | ".join(out["sources"]))
    print(f"[status={out['status']} tools={out['tools']} thread={out['thread']}]")


def cmd_kb(rt, a):
    plants = rt.tools(_token(a.user), a.user, "kb-cli").plants()
    hits = rt.knowledge.search(a.query, plants)
    print(f"{a.user} can read plants {plants}; approved hits:")
    for h in hits:
        print(f"  {h['id']}: {h['title']} (approved by {h['approver']})")
    drafts = rt.knowledge.db.execute("SELECT id, title FROM docs WHERE status = 'draft'").fetchall()
    if drafts:
        print("drafts waiting for review (never returned by search):")
        for d in drafts:
            print(f"  {d['id']}: {d['title']}")


def cmd_audit(rt, a):
    for r in rt.store.audit_rows(a.thread):
        print(f"{r['at']} {r['actor']:10} {r['thread']:14} {r['tool']:18} status={r['status']} {r['ms']}ms "
              f"trace={r['trace_id'] or '-'} args={r['args']}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m agent")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("patrol", help="run one patrol scan (or loop with --every)")
    s.add_argument("--every", type=int, default=0, help="seconds between scans")
    sub.add_parser("inbox", help="show sent notifications")
    sub.add_parser("incidents", help="list incidents and what each one is waiting for")
    s = sub.add_parser("show", help="full state of one incident thread")
    s.add_argument("incident")
    for name in ("ack", "false-alarm"):
        s = sub.add_parser(name)
        s.add_argument("incident")
        s.add_argument("--by", required=True)
    s = sub.add_parser("timeout", help="simulate the escalation timer firing")
    s.add_argument("incident")
    s = sub.add_parser("close")
    s.add_argument("incident")
    s.add_argument("--by", required=True)
    s.add_argument("--cause", required=True)
    s.add_argument("--action", required=True)
    s.add_argument("--containment", default="")
    s.add_argument("--prevention", default="")
    s = sub.add_parser("review", help="approve or reject the agent's draft report")
    s.add_argument("incident")
    s.add_argument("--by", required=True)
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--approve", action="store_true")
    g.add_argument("--reject", action="store_true")
    s.add_argument("--body-file", help="edited report text to publish instead of the draft")
    s = sub.add_parser("ask")
    s.add_argument("--user", required=True, choices=["alice", "bob", "carol"])
    s.add_argument("question")
    s = sub.add_parser("kb", help="search the knowledge base as a user")
    s.add_argument("--user", required=True, choices=["alice", "bob", "carol"])
    s.add_argument("query")
    s = sub.add_parser("audit")
    s.add_argument("--thread")
    a = p.parse_args(argv)

    rt = make_runtime()
    try:
        if a.cmd == "ack":
            actions.ack(rt, a.incident, a.by)
        elif a.cmd == "false-alarm":
            actions.false_alarm(rt, a.incident, a.by)
        elif a.cmd == "timeout":
            actions.timeout(rt, a.incident)
        elif a.cmd == "close":
            actions.close(rt, a.incident, a.by, a.cause, a.action, a.containment, a.prevention)
        elif a.cmd == "review":
            body = open(a.body_file, encoding="utf-8").read() if a.body_file else None
            actions.review(rt, a.incident, a.by, a.approve, body)
        else:
            {"patrol": cmd_patrol, "inbox": cmd_inbox, "incidents": cmd_incidents, "show": cmd_show,
             "ask": cmd_ask, "kb": cmd_kb, "audit": cmd_audit}[a.cmd](rt, a)
            return
    except actions.NotWaiting as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
    inc = rt.store.incident(a.incident)
    w = actions.waiting_for(rt, a.incident)
    print(f"{a.incident}: status={inc['status']} waiting_for={w['type'] if w else '-'}")


if __name__ == "__main__":
    main()
