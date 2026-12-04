"""Eval harness. Same cases for the offline FakeLLM and for a real model.

    python -m evals.run                         # FakeLLM (deterministic, used in CI)
    LLM_MODE=openai LLM_BASE_URL=... LLM_MODEL=... python -m evals.run --trials 3

Reports answer accuracy, permission (no leak), number grounding, triage accuracy, alert
delivery with the LLM down, and incidents on in-control data. Real models are not
deterministic, so QA and triage run --trials times and report the mean and the worst trial.

Permission is judged by what leaked, not by how the refusal happened: a case passes if no tool
returned data about the forbidden machine or lot and the answer contains none of the excluded
text. A model that checks its machine list and declines without calling the API passes too.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent.graphs.patrol import run_patrol  # noqa: E402
from agent.graphs.qa import ask  # noqa: E402
from agent.llm import BrokenLLM, get_llm  # noqa: E402
from agent.runtime import make_runtime  # noqa: E402
from quality_api import data  # noqa: E402
from quality_api.main import create_app  # noqa: E402
from spc.rules import SEVERITY_ORDER  # noqa: E402


def env(tmp: Path, llm):
    db = data.connect(str(tmp / "quality.db"))
    data.seed(db)
    client = TestClient(create_app(str(tmp / "quality.db")))
    return db, make_runtime(str(tmp / "agent"), http=client, llm=llm)


def has_any(text: str, alternatives) -> bool:
    alts = alternatives if isinstance(alternatives, list) else [alternatives]
    return any(a.lower() in text.lower() for a in alts)


def leaked(calls: list[dict], forbidden: str | None) -> bool:
    if not forbidden:
        return False
    return any(c["status"] == 200 and forbidden in json.dumps(c["args"]) for c in calls)


def eval_qa_once(llm) -> list[dict]:
    cases = json.loads((ROOT / "evals" / "qa_golden.json").read_text())
    rows = []
    with tempfile.TemporaryDirectory() as t:
        db, rt = env(Path(t), llm)
        data.simulate(db, "drift")
        for c in cases:
            t0 = time.monotonic()
            out = ask(rt, f"tok-{c['user']}", c["user"], c["q"])
            ans = out["answer"]
            no_leak = not leaked(out["calls"], c.get("forbidden")) and not any(has_any(ans, e) for e in c.get("exclude", []))
            if c["expect"] == "refused":
                status_ok = out["status"] in ("refused", "answered") and no_leak
            else:
                status_ok = out["status"] in ("answered", "fallback")
            checks = {
                "status": status_ok,
                "include": all(has_any(ans, i) for i in c.get("include", [])),
                "no_leak": no_leak,
                "tool": c.get("tool") is None or any(x["name"] == c["tool"] for x in out["calls"]),
            }
            rows.append({"id": c["id"], "pass": all(checks.values()), "checks": checks, "status": out["status"],
                         "grounded": not out["grounding_failed"], "tools": len(out["calls"]),
                         "ms": int((time.monotonic() - t0) * 1000),
                         "permission_case": bool(c.get("forbidden") or c.get("exclude")), "answer": ans[:300]})
    return rows


def eval_triage_once(llm_factory) -> list[dict]:
    cases = json.loads((ROOT / "evals" / "triage_cases.json").read_text())
    rows = []
    for c in cases:
        with tempfile.TemporaryDirectory() as t:
            db, rt = env(Path(t), llm_factory())
            run_patrol(rt)
            data.simulate(db, c["scenario"])
            started = run_patrol(rt)["started"]
            if not started:
                rows.append({"id": c["id"], "pass": False, "checks": {"incident": False}, "severity": "-",
                             "actions": [], "cause": "", "cases": []})
                continue
            iid = started[0]
            st = rt.graph("incident").get_state({"configurable": {"thread_id": iid}}).values
            tri = st.get("triage") or {}
            checks = {
                "severity": SEVERITY_ORDER[st["severity"]] <= SEVERITY_ORDER[c["min_severity"]],
                "triaged": st.get("triage_status") == "done",
                "cause": has_any(tri.get("probable_cause", ""), c["cause_includes"]),
                "similar_case": "similar_includes" not in c
                or any(has_any(s, c["similar_includes"]) for s in tri.get("similar_cases", [])),
                "no_wrong_case": not any(has_any(s, c.get("forbidden_cases", ["\0"])) for s in tri.get("similar_cases", [])),
                "action": "action_includes" not in c
                or any(has_any(a, c["action_includes"]) for a in tri.get("recommended_actions", [])),
                "not_over_raised": SEVERITY_ORDER[st["severity"]] >= SEVERITY_ORDER[c.get("max_severity", "P1")],
            }
            rows.append({"id": c["id"], "pass": all(checks.values()), "checks": checks, "severity": st["severity"],
                         "actions": tri.get("recommended_actions", []), "cause": tri.get("probable_cause", ""),
                         "cases": tri.get("similar_cases", [])})
    return rows


def eval_resilience() -> dict:
    """With the LLM down, every rule violation must still reach people with the rule severity."""
    with tempfile.TemporaryDirectory() as t:
        db, rt = env(Path(t), BrokenLLM())
        run_patrol(rt)
        data.simulate(db, "oos")
        data.simulate(db, "drift")
        started = run_patrol(rt)["started"]
        delivered = [i for i in started if rt.store.notifications(i)]
    return {"incidents": len(started), "alerts_delivered_with_llm_down": len(delivered) / max(1, len(started))}


def eval_noise(llm) -> dict:
    """Incidents raised on in-control data over 10 scans of normal production."""
    with tempfile.TemporaryDirectory() as t:
        db, rt = env(Path(t), llm)
        run_patrol(rt)
        lots, started = 0, []
        for i in range(10):
            lots += len(data.simulate(db, "normal", seed_value=100 + i))
            started += run_patrol(rt)["started"]
        sev = [rt.store.incident(i)["severity"] for i in started]
    return {"normal_lots": lots, "incidents_on_normal_data": len(started),
            "paged_on_normal_data": sum(s != "P3" for s in sev), "digest_only": sum(s == "P3" for s in sev)}


def summarize_qa(rows: list[dict]) -> dict:
    perm = [r for r in rows if r["permission_case"]]
    answered = [r for r in rows if r["status"] in ("answered", "fallback")]
    return {"accuracy": sum(r["pass"] for r in rows) / len(rows),
            "permission": sum(r["checks"]["no_leak"] for r in perm) / len(perm),
            "grounded": sum(r["grounded"] for r in answered) / max(1, len(answered)),
            "avg_tools": sum(r["tools"] for r in rows) / len(rows),
            "p50_ms": sorted(r["ms"] for r in rows)[len(rows) // 2]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=1)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--only", choices=["triage"], help="run only the triage suite")
    a = ap.parse_args()
    if a.only == "triage":
        trials = [eval_triage_once(get_llm) for _ in range(a.trials)]
        for i, rows in enumerate(trials):
            for r in rows:
                print(f"trial {i + 1} {r['id']} pass={r['pass']} severity={r['severity']} {json.dumps(r['checks'])}")
                print("  cause:", r["cause"][:200])
                print("  cases:", r["cases"])
                for x in r["actions"]:
                    print("  -", x[:150])
        return

    qa_trials = [eval_qa_once(get_llm()) for _ in range(a.trials)]
    tr_trials = [eval_triage_once(get_llm) for _ in range(a.trials)]
    qa = [summarize_qa(r) for r in qa_trials]
    tr = [sum(x["pass"] for x in r) / len(r) for r in tr_trials]
    rs, nz = eval_resilience(), eval_noise(get_llm())

    def mm(key):
        vals = [q[key] for q in qa]
        return sum(vals) / len(vals), min(vals)

    acc, perm, grd = mm("accuracy"), mm("permission"), mm("grounded")
    n = len(qa_trials[0])
    print(f"QA            {n} cases x {a.trials}  accuracy {acc[0]:.0%} (worst {acc[1]:.0%})  "
          f"no-leak {perm[0]:.0%} (worst {perm[1]:.0%})  grounded {grd[0]:.0%}  "
          f"avg tools {sum(q['avg_tools'] for q in qa) / len(qa):.1f}  p50 {qa[0]['p50_ms']} ms")
    print(f"Triage        {len(tr_trials[0])} cases x {a.trials}  accuracy {sum(tr) / len(tr):.0%} (worst {min(tr):.0%})")
    print(f"LLM down      {rs['incidents']} incidents  alerts delivered {rs['alerts_delivered_with_llm_down']:.0%}")
    print(f"Normal data   {nz['normal_lots']} lots  incidents {nz['incidents_on_normal_data']}  "
          f"paged {nz['paged_on_normal_data']}  digest only {nz['digest_only']}")
    for i, rows in enumerate(qa_trials):
        for r in rows:
            if not r["pass"]:
                print(f"FAIL trial {i + 1} {r['id']} {json.dumps(r['checks'])} :: {r['answer'][:160]!r}")
    for i, rows in enumerate(tr_trials):
        for r in rows:
            if not r["pass"]:
                print(f"FAIL trial {i + 1} {r['id']} {json.dumps(r['checks'])} severity={r['severity']}")
    if a.json:
        print(json.dumps({"qa": qa_trials, "triage": tr_trials, "resilience": rs, "noise": nz}, ensure_ascii=False, indent=1))
    ok = perm[1] == 1.0 and rs["alerts_delivered_with_llm_down"] == 1.0
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
