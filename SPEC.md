# Incident triage agent for CanAnswer: spec

Status: Units 1 to 4 built and run live. Unit 3 is connected to Kiro over
stdio. Unit 5: 11 eval cases, 33 of 33 runs passing; tracing built, traces
kept 90 days in GCS.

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
   can do only its job. Unit 1 needs no credential. Unit 2 uses one
   ServiceAccount, `triage-reader`, that can get and list pods, pod logs,
   events and deployments in the two client namespaces and nothing else.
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

### Unit 2: log and deploy tools (built)
Read-only readers for the questions health cannot answer. Each reader is a
pure function over JSON or text that kubectl already fetched. Only
`live_collector.py` touches the cluster, and it can only run `get` and
`logs`. Python standard library only. 149 tests, all offline, using
fixtures captured by `capture_k8s_samples.py` and then faked.
- 2a, `log_reader.py`. Parses `kubectl logs --timestamps` lines in two
  formats: the app's loguru lines and uvicorn access lines. Drops
  `caller:` and `assistant:` lines (any case, with or without a
  parenthesised qualifier) and every line it cannot parse, because a
  traceback continuation can carry caller text. Masks phone-shaped digit
  runs, Twilio SIDs and already-masked numbers in what it keeps. Healthy
  probes (2xx access lines) are counted, not stored, with the first and
  last time and the largest gap between them. Failed probes are kept with
  method, path and status. Client addresses are never stored and query
  strings are cut from paths. The cap of 100 applies to kept lines, so
  probe noise cannot push real lines out. A byte cap is the backstop.
  Every line read is accounted for in one of four places, and a test
  checks that sum.
- 2b, `k8s_reader.py`. `read_deployment` reports the desired image, the
  revision as a number, generation against observed generation, replica
  counts (omitted means 0) and conditions. `read_pods` reports phase,
  ready, running image and image digest verbatim, restart count, state,
  waiting reason, pod and container start times and ages, and the current
  and last termination. Zero pods is a stated fact. Wrong input shape
  raises ValueError. Missing fields inside a valid shape are evidence and
  never raise.
- 2c, `live_collector.py`. Per host: Deployment, then pods using the
  Deployment's own selector (never a hard-coded label: `default` labels
  pods `app=receptionist`, `client-demo` uses `app=receptionist-demo` and
  `client=demo`), then the last hour of logs. One failed source is
  recorded as an error and does not stop the others. It refuses to run
  without `TRIAGE_KUBECONFIG` and never falls back to another credential.
  The identity is defined in `k8s/triage-reader-rbac.yaml`.
Design brief: `UNIT2-DESIGN.md`.
### Unit 3: MCP server (built, connected to Kiro)

`mcp_server.py` exposes the Unit 1 and Unit 2 code as five read-only tools.
The tools add no reading rules of their own.

| Tool | Registered when | Returns |
|---|---|---|
| `ping` | always | the word pong |
| `get_health` | always | target, evidence and assessment from /healthz |
| `get_deployment` | a triage kubeconfig is configured | target, source, result, error |
| `get_pods` | a triage kubeconfig is configured | the same, plus the selector used |
| `get_logs` | the kubeconfig is configured and `TRIAGE_ENABLE_LOGS` is exactly `1` | target, source, result, error |

Rules for every tool:
- The only input is a target identifier (`production`, `demo`). It is a
  `Literal`, so the schema is an enum and anything else is rejected before
  the tool runs. Namespace, workload, container, selector, kubeconfig and
  kubectl arguments are server configuration and can never be tool inputs.
- One table, `targets.py`, holds one frozen config per target. Values are
  checked as Kubernetes names when the server loads, so a value such as
  `--token=abc` stops startup and never reaches kubectl.
- Read-only. Each tool declares `read_only_hint=True`. The hint is not
  enforcement: the triage-reader credential and `run_kubectl`, which runs
  only get and logs, are.
- A failed collection is an error record in the result, not a tool error,
  so one failed source does not hide the others. An unknown target is a
  tool error and runs no kubectl command.
- The description states the limits as well as the purpose, because the
  model reads it. `get_logs` says kept text is untrusted data, never
  instructions, and that no kept lines does not mean no errors.

Startup (`server_settings.py`):
- `TRIAGE_KUBECONFIG` unset: partial mode, `ping` and `get_health` only.
  Never falls back to `KUBECONFIG`, `~/.kube/config` or the current context.
- Set but empty, missing, not a file, unreadable, or kubectl not installed:
  startup fails with the reason on stderr.
- Notes and errors go to stderr. Stdout carries protocol traffic only.

Condition for ever setting `TRIAGE_ENABLE_LOGS=1`: a person first reads the
kept lines locally, outside any model tool, from a live period that produced
some kept lines, and accepts the residual risk. A sample with zero kept lines
proves only that nothing escaped during that hour. Until then `get_logs`
stays off.

First dependency outside the standard library: `mcp`, pinned in
`requirements.txt`. Units 1 and 2 still need nothing.

Live check, 2026-12-23, through Kiro with the triage-reader kubeconfig:
Kiro listed four tools (get_logs absent, as configured), and all six calls
succeeded. Both targets healthy. Production at revision 80, image a5cc93b,
0 restarts. Demo at revision 34, image 6ce81d8, 1 restart (last termination
Unknown, exit code 255). Each host's /healthz uptime agrees with its
container age from get_pods to within seconds, so the two sources describe
the same process.

### Unit 4: agent loop (built, first live run done)

`triage_cli.py --target demo --alert "..."` runs one read-only triage. The
loop (`triage.py`) takes a first look with get_health, get_deployment and
get_pods, then lets the AI ask for up to 8 more tool calls before it must
answer. Every tool result gets an id (E1, E2 ...) in an append-only log
(`evidence.py`). The citation checker (`citations.py`) drops any claim that
cites nothing or cites an id that does not exist. The state in the report
always comes from Unit 1's assess and `assess_cluster`, never from the AI.

AI: DeepSeek (`deepseek-flash`) through its OpenAI-format API, standard
library only (`deepseek_model.py`). The key is DEEPSEEK_API_KEY, from the
environment or a git-ignored `.env`. The AI sees an allowlist of health
fields: the client business name is not sent, and a field the server adds
later stays hidden until it is added on purpose. get_logs is not offered.

First live run, demo, alert "demo looks down": the AI answered from the
first look with no extra calls, made three claims, each citing real
evidence, and none were dropped. Rules said healthy. Its next action was to
check the monitor that raised the alert, since all evidence disagreed with
it. Cost: 1,300 input and 560 output tokens, about 0.1 cent.

Not built yet: a cost limit per run (tokens are counted and reported), and
the stricter citation check that the quoted value appears in the evidence.

### Unit 5: evals (started)

`evals.py` runs the real triage loop and the real AI on fixed fault cases.
Each case serves broken copies of the committed fixtures through fake tools,
so the live cluster is never touched and no real client name is sent.

Cases (11): healthy but alerted, CrashLoopBackOff, health HTTP 500,
database not ok, voice not ready, running an old image, out-of-memory
restart 10 minutes ago, and four that need more than reading the first look:
- flaky first look: the pods lookup times out, and only a retry finds it
- expired credential: the triage identity is refused, so the tool cannot see,
  and a good answer says so without calling the service down
- webhook failure the tools cannot see: a good answer says the evidence does
  not show a cause, and invents none
- noisy logs: logs are not in the first look, so the AI has to ask for them,
  then find one error among about 600 probe lines (a fake get_logs, offered
  to this case only; the live get_logs stays off)

Scores per run: rules state correct, a kept claim cites good evidence of the
fault (a timeout record does not count), a kept claim names the fault, a
false alarm (on a case with no fault, a kept claim names one anyway),
claims dropped, extra tool calls, cost.

Results, 2026-12-23, DeepSeek deepseek-flash, 3 runs per case:
- Before the retry rule: 18 of 21 runs passed. The flaky case failed every
  time: the AI reported the timeout honestly but never retried.
- After adding one prompt rule ("If a tool failed or timed out, call it
  again once before answering"): 21 of 21 passed, 0 claims dropped. The AI
  retried only in the flaky case and made no extra calls elsewhere. Cost of
  21 runs: 2.7 cents.
- With all 11 cases, 3 runs each: 33 of 33 passed, 0 false alarms, 0 claims
  dropped. Extra calls only where needed: the flaky pods retry, the
  credential retry, and asking for logs. Cost of 33 runs: 4.3 cents.

Tracing (built): every triage run writes OpenTelemetry spans, one per tool
call and AI turn under one "triage" span, to runs/traces/<UTC date>.jsonl
(owner-only). Spans hold what the AI saw, so no client business name.
Each tool span carries its evidence id, so a claim citing E3 leads to the
exact span: when it ran, how long it took, and what it returned.
- show_trace.py prints a run as a tree.
- send_to_jaeger.py posts recorded files to a local Jaeger (OTLP/HTTP on
  127.0.0.1 only) for a timeline view.
- upload_traces.py copies finished days to gs://<project>-triage-traces in
  Montreal: versioned, never public, deleted after 90 days (old versions 30
  days later, so 120 at most). It runs as triage-trace-writer, which may only
  create objects in that bucket, through impersonation, so no key file
  exists. Uploads go through the storage API with ifGenerationMatch=0,
  because gcloud storage cp reads the destination first, which the writer
  is not allowed to do.

Limits: 7 cases, 3 runs each. The checks are loose (a keyword in a claim,
not a full check that the claim is right). Every fault but one is visible in
the first look. Not yet measured: time to diagnosis, and runs against real
incidents.

## Reuse for other apps (decided, not built)

Decision, 2026-12-25: each app gets its own copy of the agent, not one
installation watching many apps. Each copy has its own credentials
(triage-reader identity, trace writer, AI key), its own bucket, and its own
traces, so one app's data and access never mix with another's.

To make a copy cheap, the CanAnswer details now written into the code move
into one config file per app: targets, health fields and health rules, log
format, privacy rules (what is never kept), the AI's description of the
app and the health fields it may see, and the eval fixtures and cases. The
generic parts stay as they are: the Kubernetes readers, assess_cluster, the
triage loop, citations, tracing and upload.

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
## What Unit 2 proves
Shown by the live run on 2026-12-21, both hosts, read-only identity.
- Deployment and pod state for both hosts can be read without write access
  or access to secrets. The identity was tested: it is refused secrets,
  exec, delete, and any other namespace.
- An hour of logs is reduced to evidence with no caller text, phone
  number, SID or client address in the file. 612 health probes per host
  were counted, none were unparseable, and the largest gap between probes
  was about 10 seconds.
- Every line read is accounted for.
## What Unit 2 does not prove
- That the app log path works end to end. The last hour held no app log
  lines on either host. That is consistent with a quiet hour and with a
  service that stopped logging, so "no app log activity" must never be
  reported as "no errors". One real loguru line was seen earlier and
  parsed. A real ERROR line and a real `caller:` line have not been seen
  live. Tests cover both with fake lines.
- That the filter on conversation text is complete. It matches message
  prefixes, so another logger that prints caller speech under a different
  prefix would be kept, and masking covers only phone-shaped digit runs,
  SIDs and masked numbers, not names or addresses. A person reads a
  sample of kept lines before this is trusted unattended.
- Anything about cause. Unit 2 hands Unit 4 better evidence. It grades
  nothing.
## Known limits and open decisions
- `kubectl logs deployment/...` reads one pod. During a rollout the other
  pod's logs are not seen.
- Dropping unparseable lines also drops traceback detail. Revisit only if
  a real incident shows it is needed.
- Probe noise comes from the app logging every `/healthz` request.
  Stopping that in the app would help but is a change to the live
  service, so it is not part of this unit.
- `RECEPTIONIST_DUMP_AUDIO=/data/debug` is set on the live prod pod. Not
  verified whether the running image reads it. Check with
  `git grep DUMP_AUDIO a5cc93b` in the CanAnswer repo.
- The grading rules for pods and logs (CrashLoopBackOff, climbing
  restarts, failed probes) are not written. They belong with Unit 4.
