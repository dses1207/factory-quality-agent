#!/usr/bin/env sh
# End-to-end walkthrough in Docker. Run from the repo root: sh scripts/demo.sh
set -e
R="docker compose run --rm -q"
step() { printf '\n== %s\n' "$1"; }

docker compose down -v >/dev/null 2>&1 || true
docker compose up -d --build api >/dev/null
sleep 3

step "1. First patrol learns where 'now' is. History is not alerted."
$R agent patrol

step "2. The factory produces new lots: an impedance drift on B-LAM-02 and an out-of-spec copper lot on A-PLT-01."
$R factory simulate drift
$R factory simulate oos

step "3. Patrol: rules detect, the agent triages, people are notified."
$R agent patrol
$R agent incidents
$R agent inbox | head -14

step "4. alice (plant A only) asks about plant B. The API refuses; the agent says who can grant access."
$R agent ask --user alice "How is impedance on B-LAM-02 doing?"

step "5. bob (plant B) asks the same question."
$R agent ask --user bob "How is impedance on B-LAM-02 doing?"

IID=$($R agent incidents | awk '/A-PLT-01/{print $1}')

step "6. Nobody acknowledges the P1 in time: the timer escalates to the quality manager."
$R agent timeout "$IID"

step "7. alice acknowledges, fixes the problem and closes the incident with the real root cause."
$R agent ack "$IID" --by alice
$R agent close "$IID" --by alice --cause "Anodes depleted in cells 3 and 4" \
  --action "Replaced anodes and re-ran the bath analysis" --containment "Stopped loading; lot sent to material review"

step "8. The agent drafted an 8D report. Drafts are never returned by search."
$R agent kb --user alice "anode depletion copper"

step "9. The process engineer approves it. Now the next triage can find it."
$R agent review "$IID" --by a-process-engineer --approve
$R agent kb --user alice "anode depletion copper"

step "10. Every tool call is in the audit log with the API trace id."
$R agent audit | tail -5
