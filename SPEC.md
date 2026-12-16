# Incident triage agent for CanAnswer: spec

Status: Unit 1 built 2026-12-11. Units 2 to 5 are planned, not built.

## Problem

CanAnswer runs a live phone line. When something breaks, the first minutes
go to manual questions: is it up, is the database ok, is voice ready, what
changed, what do the logs say. That gathering is mechanical, and doing it
by hand under pressure is where steps get skipped and wrong conclusions
get drawn. One known trap: the root of cananswer.ca is a Twilio webhook, so
a browser visit returns 403 by design. Treating that 403 as an outage is a
false alarm this system must never produce.

The goal is an agent that gathers the evidence, states a diagnosis with the
evidence attached, and names the next human action. It is a triage tool,
not an autopilot.

## Users

- Che, the operator. One person, on call for his own system, who wants the
  evidence in one place before he touches anything.
- Later, a scheduler that runs the collector on an interval and only wakes
  a human when the state is not healthy.

## Hard boundaries

These do not relax in later units without a deliberate decision recorded
here.

1. Read-only by default. The agent observes. It does not restart, deploy,
   delete, edit configuration, or send messages to customers.
2. Evidence only. Every claim in an assessment or diagnosis cites a field
   or a log line that was actually collected. No evidence, no claim. When
   the evidence cannot support a conclusion, the answer is unknown.
3. Approval before writes. If a write action is ever added, a human
   approves that specific action first, and the approval is logged. No
   standing permission.
4. Least privilege per tool. Each tool gets its own scoped credential that
   can do only its job. Unit 1 needs no credential at all.
5. No secrets in evidence. Collected fields are allowlisted, so internal
   paths and any future sensitive field stay out of evidence files.
6. The webhook root is never a health signal. Health comes from /healthz
   only.

## Architecture by units

Built one unit at a time, each explainable in one sitting.

### Unit 1: evidence collector (built)

Fetches https://cananswer.ca/healthz and https://demo.cananswer.ca/healthz
with a timeout, records timestamp, latency, HTTP status, allowlisted
fields or the exact error, and derives a deterministic state: healthy,
degraded, down, or unknown. Python standard library only. No credential,
no model, no MCP.

### Unit 2: log and deploy tools (next, design ready)

Read-only tools for the questions health cannot answer: recent service
logs, last deploy time and commit, service status. This is where the first
credential appears, so it is also where scoping gets decided: a read-only
identity that can view logs and nothing else. Output stays structured
evidence in the same shape as Unit 1. Design brief:
`UNIT2-DESIGN.md`, written 2026-12-11 from the live repo. Key finding:
`pipeline/llm_brain.py` logs full caller utterances, so Unit 2 drops
`caller:` and `assistant:` lines from evidence and counts them. Awaiting
Che's call on the credential: dedicated read-only ServiceAccount
(recommended), reuse of the admin kubeconfig (not recommended), or manual
log export. No code touches the cluster until he picks.

### Unit 3: MCP server

Expose the Unit 1 and Unit 2 tools through an MCP server, so the tool
contract is standard: named tools, typed inputs, structured results. The
tools do not change; only the doorway does.

### Unit 4: agent loop

A model receives an alert plus the tools, decides what evidence to gather,
and returns a diagnosis with cited evidence, a confidence statement, and
the next human action. Guardrails: a step budget, a cost budget, read-only
tools only, and a hard rule that uncited claims are dropped.

### Unit 5: evals and tracing

A fixed eval set of real and injected faults: bad deploy, database down,
voice not ready, webhook failure, expired credential, noisy logs, and the
healthy case that must not alarm. OpenTelemetry traces for every model and
tool call. Results reported as numbers, not impressions.

## Success metrics

Measured in Unit 5, defined now so the build aims at them.

- Correct cause: share of eval incidents where the named cause matches the
  injected or known cause.
- Time to diagnosis: alert to finished diagnosis, compared with the manual
  checklist.
- False alarms: healthy eval cases called degraded or down. Target zero,
  including the webhook 403 trap.
- Uncited claims: claims in a diagnosis with no evidence behind them.
  Target zero.
- Cost per incident: model spend for one triage run.
- Coverage honesty: cases answered unknown when evidence was genuinely
  insufficient, counted as correct behavior, not failure.

## What Unit 1 proves

- Both live hosts can be observed from outside, with no credential, and the
  observation lands in a stable, versioned JSON shape.
- The state rules handle the failure shapes we can already name: degraded
  database, voice not ready, HTTP 500, timeout, connection refused,
  malformed JSON, and a missing critical field. Each is covered by a test
  with a fake response.
- Conclusions are checkable: every reason cites the field it came from.

## What Unit 1 does not prove

- Why anything is broken. Health says what state, never what cause. Cause
  needs logs and deploy history, which is Unit 2.
- That the phone line works end to end. A healthy /healthz does not prove
  Twilio can deliver a call, that audio streams, or that a booking lands.
- Anything about an agent. There is no model, no MCP server, no tool
  selection, and no eval result yet. Unit 1 is deterministic code.
- Availability over time. One run is one sample. History needs scheduled
  runs and storage, which is not in this unit.
- That cumulative counters mean trouble. sms.failed counts since boot, so
  Unit 1 records it and deliberately does not grade on it.
