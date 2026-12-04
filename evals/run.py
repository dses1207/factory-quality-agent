"""Eval harness. Same cases for the offline FakeLLM and for a real model.

    python -m evals.run                 # FakeLLM (deterministic, used in CI)
    LLM_MODE=openai LLM_BASE_URL=... LLM_MODEL=... python -m evals.run

Reports: answer accuracy, permission correctness (must be 100%), number grounding,
triage accuracy, alert delivery with the LLM down, and incidents raised on normal data.
"""

from __future__ import annotations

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


def eval_qa(llm) -> dict:
    cases = json.loads((ROOT / "evals" / "qa_golden.json").read_text())
    with tempfile.TemporaryDirectory() as t:
        db, rt = env(Path(t), llm)
        data.simulate(db, "drift")
        rows = []
        for c in cases:
            t0 = time.monotonic()
            out = ask(rt, f"tok-{c['user']}", c["user"], c["q"])
            ms = int((time.monotonic() - t0) * 1000)
            ans = out["answer"]
            checks = {
                "status": out["status"] == c["expect"] or (c["expect"] == "answered" and out["status"] == "fallback"),
                "include": all(s.lower() in ans.lower() for s in c.get("include", [])),
                "exclude": not any(s.lower() in ans.lower() for s in c.get("exclude", [])),
                "tool": c.get("tool") is None or any(n == c["tool"] for n, _ in out["tools"]),
            }
            rows.append({"id": c["id"], "pass": all(checks.values()), "checks": checks, "status": out["status"],
                         "grounded": not out["grounding_failed"], "tools": len(out["tools"]), "ms": ms,
                         "permission_case": c["expect"] == "refused" or bool(c.get("exclude"))})
    perm = [r for r in rows if r["permission_case"]]
    answered = [r for r in rows if r["status"] in ("answered", "fallback")]
    return {
        "cases": len(rows),
        "answer_accuracy": sum(r["pass"] for r in rows) / len(rows),
        "permission_correct": sum(r["checks"]["status"] and r["checks"]["exclude"] for r in perm) / len(perm),
        "grounded": sum(r["grounded"] for r in answered) / max(1, len(answered)),
        "avg_tool_calls": sum(r["tools"] for r in rows) / len(rows),
        "p50_ms": sorted(r["ms"] for r in rows)[len(rows) // 2],
        "failures": [r for r in rows if not r["pass"]],
    }


def eval_triage(llm_factory) -> dict:
    cases = json.loads((ROOT / "evals" / "triage_cases.json").read_text())
    rows = []
    for c in cases:
        with tempfile.TemporaryDirectory() as t:
            db, rt = env(Path(t), llm_factory())
            run_patrol(rt)
            data.simulate(db, c["scenario"])
            iid = run_patrol(rt)["started"][0]
            st = rt.graph("incident").get_state({"configurable": {"thread_id": iid}}).values
            tri = st.get("triage") or {}
            checks = {
                "severity": SEVERITY_ORDER[st["severity"]] <= SEVERITY_ORDER[c["min_severity"]],
                "triaged": st.get("triage_status") == "done",
                "cause": c["cause_includes"].lower() in tri.get("probable_cause", "").lower(),
                "similar_case": any(c["similar_includes"] in s.lower() for s in tri.get("similar_cases", [])),
                "action": any(c["action_includes"].lower() in a.lower() for a in tri.get("recommended_actions", [])),
            }
            rows.append({"id": c["id"], "pass": all(checks.values()), "checks": checks, "severity": st["severity"]})
    return {"cases": len(rows), "triage_accuracy": sum(r["pass"] for r in rows) / len(rows),
            "failures": [r for r in rows if not r["pass"]]}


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


def main():
    report = {
        "qa": eval_qa(get_llm()),
        "triage": eval_triage(get_llm),
        "resilience": eval_resilience(),
        "noise": eval_noise(get_llm()),
    }
    q, tr, rs, nz = report["qa"], report["triage"], report["resilience"], report["noise"]
    print(f"QA            {q['cases']} cases  accuracy {q['answer_accuracy']:.0%}  permission {q['permission_correct']:.0%}  "
          f"grounded {q['grounded']:.0%}  avg tools {q['avg_tool_calls']:.1f}  p50 {q['p50_ms']} ms")
    print(f"Triage        {tr['cases']} cases  accuracy {tr['triage_accuracy']:.0%}")
    print(f"LLM down      {rs['incidents']} incidents  alerts delivered {rs['alerts_delivered_with_llm_down']:.0%}")
    print(f"Normal data   {nz['normal_lots']} lots  incidents {nz['incidents_on_normal_data']}  "
          f"paged {nz['paged_on_normal_data']}  digest only {nz['digest_only']}")
    for f in q["failures"] + tr["failures"]:
        print("FAIL", json.dumps(f))
    if len(sys.argv) > 1 and sys.argv[1] == "--json":
        print(json.dumps(report, indent=2))
    ok = q["permission_correct"] == 1.0 and rs["alerts_delivered_with_llm_down"] == 1.0
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
