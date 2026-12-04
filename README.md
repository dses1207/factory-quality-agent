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
| Model cites a past case that retrieval never returned | Dropped; only approved, retrieved cases survive | `test_similar_cases_come_from_retrieval_not_the_model` |
| Model raises a weak single-item signal to a page | Kept at P3 in the digest, with the model's suggestion shown | `test_model_cannot_page_on_a_weak_single_item_signal` |
| Prompt injection asking for another plant | API returns 403, agent refuses | `test_permission_comes_from_the_api_not_the_prompt` |
| Resource names in tool descriptions | Specs name no machine, lot or item; names only come from the filtered API | `test_tool_specs_name_no_resources` |
| Quality API unreachable | System owner notified that detection is blind | `test_unreachable_api_pages_the_system_owner` |
| Service restart while waiting for a person | Thread resumes from checkpoint, no duplicate alerts | `test_waiting_thread_survives_a_restart` |
| Crash between detection and dispatch | Watermark moves only after every event has an incident, so the next scan re-detects | `agent/graphs/patrol.py` |

Most rows in this table started as a real failure. The next section lists them.

## What real runs found

I built the first version against `FakeLLM`, where everything passed. Then I ran it against real models through the company LLM gateway (LiteLLM), and against the test database of the real SPC system inside the company network. Each row is a bug the offline tests had not caught:

| # | What happened | Fix |
|---|---|---|
| 1 | In Docker, an inherited corporate proxy sent the agent's internal calls to the proxy and every read timed out. The patrol reported "nothing new", which looks exactly like a healthy line. | Any read failure becomes a system incident for the system owner. |
| 2 | The model rejected `temperature=0`. Every call failed, the agent fell back to "unavailable", and the reason was swallowed, so it looked like an outage. | Temperature is only sent when configured, and the fallback logs why it fell back. |
| 3 | The gateway prepends a company-wide system prompt. It made models answer English questions in Chinese, overriding the agent's own instruction. | The eval accepts either language. A per-application setting in the gateway would fix it at the source. |
| 4 | Both models sometimes retrieved the matching approved case and then left it out of the triage. My first fix attached every retrieved case by code. | Reverted after #8. |
| 5 | A tool description said `"Machine id, e.g. B-LAM-02"`. Tool specs go to every user, so a plant A user's model learned a plant B machine name and mentioned it in 1 of 4 answers. The API never returned plant B data. The prompt itself leaked the name. | Specs carry no resource names, and a test enforces it. |
| 6 | On the real system, asked about "November", the model guessed the year from its training data and reported zero violations. There were two. | Today's date goes into the prompt. |
| 7 | On the real system, the model could not tell what a summary field meant (`oosTotal` is the number of inspected records, not the number of out-of-spec ones). It said so instead of guessing, which is the right behaviour, but the field name confuses people too. | Field definitions belong in the tool description, and the field is worth renaming in the SPC system itself. |
| 8 | Three new triage scenarios showed my fix for #4 was wrong. Retrieval returns cases that look alike but are not: a gauge fault got the prepreg case, and copper above spec got the case about copper below spec. | Relevance is the model's call again. The code only drops titles retrieval never returned. A missed case costs less than a wrong one, which sends people after the wrong cause. |
| 9 | On a weak signal (one item slightly high, only R3 fires), Haiku raised severity from P3 to P2 in 3 of 3 runs, which pages someone for noise. The severity floor stops a model from talking an incident down; nothing stopped it from talking one up. | Weak rules on a single item stay in the digest, and the model's suggested severity is shown there. A model can still raise R1 or multi-item signals. |

The real-system run stays inside the company: no data or results from it are in this repo.

## Evals

`python -m evals.run --trials N` runs the same cases against whichever model `LLM_MODE` selects. Real models are not deterministic, so each suite runs N times and reports the mean and the worst trial.

| Suite | What it checks |
|---|---|
| QA, 13 cases | Answer contains the expected facts (English or Chinese), uses the expected tool |
| No leak | For cases where the user lacks access: no tool returned data about the forbidden machine or lot, and the answer contains none of it. **Must be 100% in every trial; CI fails otherwise.** |
| Grounding | Share of answers whose numbers all appear in tool results |
| Triage, 5 scenarios | Severity within the expected range, cause names the right signal, next action is right, the right past case is cited and the wrong one is not |
| LLM down | Every incident still produces an alert. **Must be 100%.** |
| Noise | Incidents raised over 10 scans of in-control data, split into paged and digest-only |

The leak check judges what leaked, not how the refusal happened. My first version only counted an API 403 as a refusal. Haiku instead checked the user's machine list, saw the machine was not there, and declined without calling the API at all. That is better behaviour, and the old grader marked it as a failure.

Results, 3 trials each, through the gateway:

| | `FakeLLM` (offline) | Claude Haiku | GPT-6 Luna |
|---|---|---|---|
| QA accuracy | 100% | 100% | 100% |
| No leak (worst trial) | 100% | 100% | 100% |
| Grounded answers | 100% | 97% (one caught by the check) | 100% |
| Triage accuracy | 100% | 93% | 80% |
| Median QA latency | 10 ms | 3.0 s | 3.3 s |
| Pages on 120 in-control lots | 1 | 1 (2 before #9) | 1 (1 to 2 before #9) |

`FakeLLM` is a deterministic test double that picks tools with keyword rules. Its column tests the pipeline, not a model.

Triage per scenario, passing runs out of 3:

| Scenario | What a good triage does | Haiku | Luna |
|---|---|---|---|
| Impedance drifts up while dielectric thins | Points at prepreg, cites the prepreg case | 3 | 3 |
| Copper below spec | P1, stop loading, cites the anode case | 3 | 3 |
| Impedance jumps, dielectric flat | Suspects the gauge, does not cite the prepreg case | 2 | 0 |
| Copper above spec | P1, does not cite the low-copper case | 3 | 3 |
| Copper slightly high, only R3 | Stays in the digest | 3 | 3 |

The gauge scenario is the one models get wrong. Luna's answer is instructive: it correctly noticed that dielectric thickness had not dropped and ruled out prepreg, and it listed a re-measure on a second TDR station, but in the cause it wrote only "not yet confirmed". It ruled out the wrong cause without naming the likely one. I count that as a fail, because the cause line is what people read first in the alert.

On this set the two models are close. Haiku is a little faster and better on the hard case. I would pick on latency and cost for the patrol, then grow the eval set from closed incidents before trusting the difference.

## Run it

Requires Docker.

```bash
cp .env.example .env
sh scripts/demo.sh                 # the whole story in 10 steps
docker compose run --rm test       # 33 tests + evals with FakeLLM
```

To run the evals against a real model, set `LLM_MODE=openai`, `LLM_BASE_URL`, `LLM_API_KEY` and `LLM_MODEL` in `.env`, then `docker compose run --rm test python -m evals.run --trials 3`.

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

Working: everything in the diagrams above, the guardrails in the failure table, the eval harness, and a trial run against the real SPC system's test database with a real model.

Before production:

- A larger eval set built from closed incidents and logged questions. 13 QA cases and 5 triage scenarios are enough to find the bugs above, not to choose a model.
- Replace the stand-ins: the company SSO instead of static tokens, the RAG platform with hybrid search instead of keyword scoring, and an IM bot with ack and false-alarm buttons instead of the inbox table. Permission was not covered in the real-system trial because local auth was off.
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
tests/          33 tests
```
