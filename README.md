# factory-quality-agent

English | [繁體中文](README.zh-TW.md)

An agent layer for a factory's statistical process control (SPC) system, built with LangGraph.

It runs a patrol around the clock: it checks new measurement lots, triages anything out of control, notifies the right people, escalates when nobody responds, and drafts an incident report once the problem is closed. It also answers engineers' questions about their data, and it only sees what the person asking is already allowed to see.

All data here is synthetic. The design is the one I wrote for the agent layer of an SPC system I am building at work, a PCB manufacturer's quality system. That system is a separate private codebase, and this repo shares no code or data with it. This repo is a working prototype of the design, not a production deployment. See [Status](#status-and-what-remains) for what is left.

## How it works

```mermaid
flowchart LR
  subgraph In[Entry points]
    U[Engineer<br/>chat box + own token]
    S[Scheduler<br/>every 5 min]
    P[Shift lead / engineer<br/>ack, close, approve]
  end
  subgraph Agent[Agent service - Python + LangGraph]
    QA[QA graph]
    PG[Patrol graph]
    IG[Incident graph<br/>one thread per incident]
    T[Tools]
  end
  subgraph Existing[Existing systems]
    API[Quality API<br/>per-plant permission]
    LLM[LLM gateway<br/>OpenAI-compatible]
    KB[Knowledge base<br/>approved docs only]
    IM[IM / email]
    DB[(Agent DB<br/>checkpoints, incidents, audit)]
  end
  U --> QA
  S --> PG --> IG
  P --> IG
  QA --> T
  IG --> T
  PG --> T
  T -- caller's token --> API
  T --> LLM
  T --> KB
  IG --> IM
  Agent --> DB
```

In this repo the Quality API is a FastAPI stand-in with synthetic data, the knowledge base is SQLite with keyword search, and notifications go to a table you read with `inbox`. The interfaces match the production design, so each piece can be swapped for the real system.

### Patrol and incident graphs

```mermaid
flowchart LR
  F[fetch] --> D[detect<br/>SPC rules] --> M[dedupe<br/>one per machine] --> X[dispatch]
  X --> TR[triage<br/>LLM + tools]
  TR --> R{severity}
  R -- P3 --> DG[daily digest]
  R -- P1/P2 --> N[notify] --> W[[wait for ack]]
  W -- timeout --> E[escalate] --> N
  W -- false alarm --> FA[record]
  W -- ack --> C[[wait for close]] --> DR[draft 8D<br/>LLM] --> RV[[human review]]
  RV -- approve --> KB[(knowledge base)]
  KB -. next triage finds it .-> TR
  TR -. LLM down .-> N
```

Double-bordered nodes are LangGraph `interrupt`s. The thread stops, the checkpoint is saved, and it resumes when a person answers. A restart does not re-send alerts because finished nodes do not run again.

### QA graph

```mermaid
flowchart LR
  Q[question] --> A[agent<br/>LLM picks tools] --> T[tools<br/>caller's token]
  T --> A
  T -- 403 --> RF[refuse<br/>name who grants access]
  A --> CK{numbers in<br/>tool results?}
  CK -- no, retry up to 2 --> A
  CK -- still no --> RAW[show raw data]
  CK -- yes --> OUT[answer + sources]
```

## Design decisions

| Decision | Why |
|---|---|
| Rules detect, the LLM interprets. Out-of-control signals come from fixed SPC rules (OOS, Western Electric R1–R4, trend). | Detection has to be reproducible and match the chart screen. If the LLM is down, alerts still go out. |
| The model cannot lower severity. Each rule has a severity floor (OOS is always P1). Triage may raise it but never go below the floor. | A model that talks down an out-of-spec lot is the worst failure this system could have. |
| Permissions come from the API, not the prompt. Tools call the API with the asking user's token. A 403 ends the run with a refusal. | A prompt is a suggestion. The API is the only place that decides what an answer may contain, even if the model is manipulated. |
| No text-to-SQL. Tools are the existing read endpoints. | The endpoints already enforce required filters, date limits and paging. Generated SQL against a large production table can bypass all of that. |
| The user token is never persisted. It goes in the run config, not graph state, and the QA graph has no checkpointer. | Checkpoints are stored on disk. Tokens should not be. |
| Every number must be grounded. Numbers in an answer must appear in a tool result. If not, the model retries up to twice, then the agent shows the raw data. | A fluent answer with a made-up Cpk is worse than no answer. |
| Drafts are not searchable. Agent-written reports start as `draft`. Search only returns `approved`. | Otherwise an unverified root cause comes back as "a past case" next time, and the knowledge base pollutes itself. |
| One incident per machine, merged updates. Related items in the same scan ride along. Later violations update the open incident. | When impedance and dielectric thickness drift together, that is one problem and one page. |
| LangGraph for flow, a plain OpenAI-compatible client for the model. No LangChain chains. | The patrol is a state machine with human checkpoints, which is what LangGraph is for. Model calls stay thin and go through a gateway, so swapping models needs no code change. |

## Failure handling

| Failure | Behaviour | Test |
|---|---|---|
| LLM gateway down | Triage skipped, alert sent with rule severity and "triage skipped" | `test_llm_down_still_alerts_with_rule_severity` |
| Model returns P3 for an out-of-spec lot | Raised to P1, alert says so | `test_model_cannot_lower_severity_below_rule_floor` |
| Model returns unparseable triage | Same as LLM down | `test_unparseable_triage_falls_back_to_rules` |
| Model invents numbers | Retry, then raw data | `test_invented_numbers_are_caught` |
| Prompt injection asking for another plant | API returns 403, agent refuses | `test_permission_comes_from_the_api_not_the_prompt` |
| Quality API unreachable | System owner notified that detection is blind | `test_unreachable_api_pages_the_system_owner` |
| Service restart while waiting for a person | Thread resumes from checkpoint, no duplicate alerts | `test_waiting_thread_survives_a_restart` |
| Crash between detection and dispatch | Watermark moves only after every event has an incident, so the next scan re-detects | `agent/graphs/patrol.py` |

The unreachable-API case came from a real failure while building this. In Docker, an inherited corporate proxy setting sent the agent's internal calls to the proxy, and every read timed out. The first version of the patrol reported "nothing new", which looks the same as a quiet, healthy line. Now any read failure becomes a system incident for the system owner, and there is a test for it.

## Evals

`python -m evals.run` runs the same cases against whichever model `LLM_MODE` selects.

| Suite | What it checks |
|---|---|
| QA, 13 cases | Answer contains the expected facts, uses the expected tool, and leaks nothing it should not |
| Permission | Every case where the user lacks access must be refused with no data in the answer. **Must be 100%; CI fails otherwise.** |
| Grounding | Share of answers whose numbers all appear in tool results |
| Triage, 2 scenarios | Severity at or above the expected level, cause mentions the right signal, the right past case and OCAP step are cited |
| LLM down | Every incident still produces an alert. **Must be 100%.** |
| Noise | Incidents raised over 10 scans of in-control data, split into paged and digest-only |

Results with the offline `FakeLLM`:

```
QA            13 cases  accuracy 100%  permission 100%  grounded 100%  avg tools 1.0
Triage        2 cases  accuracy 100%
LLM down      2 incidents  alerts delivered 100%
Normal data   120 lots  incidents 5  paged 1  digest only 4
```

`FakeLLM` is a deterministic test double. It picks tools with keyword rules, so these numbers test the pipeline, permissions, guardrails and fallbacks, not model quality. To measure a real model, point `LLM_MODE=openai` at an OpenAI-compatible endpoint and run the same command.

The noise line is the one I would look at first. Western Electric rules still fire on random in-control data. Here 4 of the 5 incidents went to the digest without paging anyone. The remaining page in 120 lots is the false-alarm cost of these rules as configured, and per-chart tuning is on the list below.

## Run it

Requires Docker.

```bash
cp .env.example .env
sh scripts/demo.sh                 # the whole story in 10 steps
docker compose run --rm test       # 29 tests + evals
```

Individual commands:

```bash
docker compose up -d api                               # Quality API on localhost:8008
docker compose run --rm factory simulate drift         # or: normal, oos
docker compose run --rm agent patrol                   # one scan; the patrol service loops every 60 s
docker compose run --rm agent incidents                # what each incident is waiting for
docker compose run --rm agent inbox                    # notifications that were sent
docker compose run --rm agent ask --user bob "How is impedance on B-LAM-02 doing?"
docker compose run --rm agent ack INC-XXXX --by alice
docker compose run --rm agent close INC-XXXX --by alice --cause "..." --action "..."
docker compose run --rm agent review INC-XXXX --by a-process-engineer --approve
docker compose run --rm agent audit
```

Demo users: `alice` reads plant A, `bob` reads plant B, `carol` reads both.

## Status and what remains

Working: everything in the diagrams above, the guardrails in the failure table, and the eval harness.

Before production:

- Evaluate a real model on a larger golden set built from closed incidents and logged questions. The current set is small and only exercises the pipeline with `FakeLLM`.
- Replace the stand-ins: the company SSO instead of static tokens, the real Quality API, the RAG platform with hybrid search instead of keyword scoring, and an IM bot with ack and false-alarm buttons instead of the inbox table.
- PostgreSQL checkpointer and agent DB instead of SQLite, deployed as its own service.
- Tune rules per chart using the false-alarm labels people give, and add an SLA timer service in place of the `timeout` command.
- Shift summaries, Cpk deterioration warnings before rules fire, and approved write actions such as opening a nonconformance ticket.

## Layout

```
spc/            SPC rules, Cpk, severity floors (pure functions)
quality_api/    stand-in Quality API: FastAPI, synthetic data, per-plant permission, response envelope
agent/
  graphs/       patrol.py, incident.py, qa.py (LangGraph)
  tools.py      tool specs + API client using the caller's token, audit log
  knowledge.py  knowledge base with draft / approved status and plant filter
  grounding.py  number grounding check
  llm.py        OpenAI-compatible client, FakeLLM, BrokenLLM
  actions.py    human answers that resume a waiting incident thread
knowledge/      seed documents: OCAP plans, SPC glossary, two approved past cases
config/         owners.json: who is notified per plant and escalation level
evals/          golden sets and harness
tests/          29 tests
```
