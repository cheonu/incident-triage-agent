# Incident triage agent, Unit 2: log and deploy tools (design brief)

Status: built and run live on both hosts, 2026-12-21. This file is the
original design, kept so the reasoning stays visible. Where the build
differs from it, section 9 says so and the code wins. Nothing in the
cluster was changed: the only write was the one-time apply of the
RBAC file, which also created the token Secret.

## 1. What Unit 2 answers that Unit 1 cannot

Unit 1 says what state a host is in. It never says why. When a host is
degraded or down, the next three questions are always the same:

1. What do the recent logs say?
2. What changed last? Which deploy, which commit, when?
3. Is the pod actually running, or restarting in a loop?

Unit 2 is three small read-only tools that answer those three questions
and return structured evidence in the same shape as Unit 1. Same record
pattern, same rule: every claim cites a field or a log line that was
actually collected.

## 2. The three tools, and where each fact comes from

All three sources were checked against the CanAnswer repo on 2026-12-11,
not assumed. The live system is k3s on the GCE VM `cananswer-bot`, one
`receptionist` Deployment per client namespace, image tags set from the
git short SHA by `deploy/rollout.sh`.

### Tool A: recent logs

- Question: what has the service said lately, especially errors and
  warnings?
- Source: `kubectl logs deployment/receptionist --tail=100` in the
  client namespace. This is the command already documented in
  `deploy/README.md` for checking the service by hand.
- Output: a list of log records, each with timestamp, level, and message.
  Newest last, so the order reads like the story of what happened.
- Cap: 100 lines by default, and a byte cap on the whole result, so one
  noisy hour cannot flood the evidence file.

### Tool B: last deploy

- Question: what code is running right now, and when did it arrive?
- Source: the Deployment itself. `kubectl get deployment/receptionist`
  gives the running image tag, and `rollout.sh` sets that tag from the
  git short SHA at deploy time, so the tag names the commit. Pod start
  time comes from the same read. `kubectl rollout history` gives the
  revision number if we need it.
- Output: image tag, pod start time, revision. One record, no log lines.
- Note: `rollout.sh` refuses a dirty working tree by default, so a tag
  normally means committed code. If Che ever deploys with
  `ALLOW_DIRTY=1`, the tag can lie about the code. That is a fact to
  record in the evidence, not a problem to solve here.

### Tool C: service status

- Question: is the pod up, ready, and stable?
- Source: `kubectl get pods -l app=receptionist` in the namespace.
  This is the same read `rollout.sh` already does when a deploy fails.
- Output: pod phase, ready or not, restart count, age. Restarts are a
  count, not a verdict: one restart after a deploy is normal, ten in an
  hour is a signal.

## 3. The concepts underneath

### A log is a list, and the newest lines matter most

Log lines arrive in time order and are read once from oldest to newest,
so a list is the right shape. We keep only the tail, the last 100, the
same way `rollout.sh` keeps the last 30 lines when a deploy fails. The
tradeoff is explicit: anything older than the tail is invisible to the
agent, and the evidence says how many lines were kept and how many were
left behind, so nobody mistakes a tail for the whole log.

### Deploy identity is a tag, and a tag is a key

The image tag works like a key in a dictionary: one tag names one build.
That only holds because `rollout.sh` tags from the git SHA. If two
different builds ever shared a tag, the key would stop identifying the
code, and the diagnosis would be wrong. That is why the dirty-tree rule
in section 2 matters.

### Assessment stays a pure function

Same split as Unit 1. One function collects, another function grades.
The grading rules for Unit 2 are small and deterministic: a pod in
`CrashLoopBackOff` is down, a pod with restarts climbing is degraded,
an error line naming a subsystem points at that subsystem. The model in
Unit 4 never gets to invent a cause that these rules cannot see.

## 4. The redaction rule: caller speech stays out of evidence

This is the one finding that changes the design. The logs are not just
system chatter. `pipeline/llm_brain.py` logs full caller utterances and
assistant replies:

- `logger.info("caller: {}", text)`
- `logger.info("assistant: {}", reply)`

A caller saying their name, address, or phone number out loud lands in
the log as plain text. Phone numbers are masked in some places
(`_mask` in `app/main.py`), but caller speech is not masked anywhere.

So Unit 2 applies this rule before anything is written to an evidence
file:

1. Lines starting with `caller:` or `assistant:` are dropped, not
   stored. They are conversation content, not triage signal.
2. Phone-number-shaped digit strings in kept lines are masked the same
   way `_mask` does it.
3. The evidence records how many lines were dropped and why, so a
   diagnosis that says "no errors in the last 100 lines" is honest
   about what 100 lines means.

This is also why the credential matters. Whoever can read these logs can
read caller speech. A read-only log identity is still an identity with
access to customer conversations, and it must be scoped to the two
client namespaces only.

## 5. The decision Che has to make: the log identity

Unit 2 cannot be built past the design until this is picked. Three
options, in order of preference.

### Option 1 (recommended): a dedicated read-only ServiceAccount

- Che creates one ServiceAccount in the cluster, bound to a Role that
  allows only `get` and `list` on pods, `pods/log`, deployments, and
  events, in the two client namespaces only. No secrets, no exec, no
  delete, no other namespaces.
- The agent gets a kubeconfig that holds only that token. It can read
  logs and status and nothing else, even if the agent code is wrong.
- Cost: Che runs one `kubectl apply` once on his Mac, and tells me the
  two namespace names. I write the YAML, he applies it.

### Option 2: reuse the admin kubeconfig

- The agent uses Che's existing `~/.kube/config-cananswer`, which is
  cluster admin.
- Cost: zero setup. Problem: it breaks boundary 4 of the spec, least
  privilege per tool. A bug or a prompt injection in Unit 4 could then
  restart, delete, or reconfigure the live service. Not recommended.

### Option 3: manual log export, no credential

- Che runs `kubectl logs` himself and hands the file to the agent.
- Cost: no credential at all. Problem: it is not a tool, it is a chore,
  and the agent cannot triage at 2 AM without him. Useful as a fallback
  for testing Unit 2, not as the design.

## 6. Build order, one small unit at a time

Unit 2 splits into three small pieces, each tested before the next
starts, following the same pattern as Unit 1.

- **2a, log reader.** Parse log lines into records and apply the
  redaction rule. Tested first with fake log lines written by hand,
  including a `caller:` line with a name and number in it, so the test
  proves the line is dropped and counted. No cluster needed.
- **2b, deploy and status readers.** Read a Deployment and a pod list
  into evidence records. Tested with fake `kubectl` output saved to
  files. No cluster needed.
- **2c, live wiring.** Point the readers at the real cluster through
  whichever credential Che picks in section 5, and run once against
  both live hosts. This is the only piece that touches the cluster.

## 7. What Unit 2 does not do

- It does not read secrets. The `receptionist-secrets` Secret holds
  Twilio and Deepgram credentials and is never a log or status source.
- It does not prove a call works end to end. That is still
  `tools/verify_deployment.py`, which Unit 2 does not replace.
- It does not decide a cause on its own. It hands Unit 4 better
  evidence. A log line that says the database refused a connection is
  evidence for "database down". It is not proof until health agrees.
- It does not cover the watchdog VM or UptimeRobot. Those watch from
  outside; Unit 2 watches from inside the cluster.

## 8. Gap for Che to fill in (resolved)

The two namespace names are `default` for cananswer.ca and `client-demo`
for demo.cananswer.ca. The credential is option 1, a dedicated read-only
ServiceAccount, with a long-lived token held in a kubeconfig outside the
repo.

## 9. What changed between the design and the build

Found by building against fixtures and then against the live cluster.

- **Pods are found by the Deployment's own selector, not
  `app=receptionist`.** The demo namespace labels its pods
  `app=receptionist-demo` and `client=demo`. The label in section 2
  returned zero pods there, which would read as "demo is down". The
  collector now takes the selector from the Deployment and skips pods,
  with an error, if it has none.
- **The revision comes from the Deployment annotation, not
  `kubectl rollout history`.** That command needs ReplicaSet access the
  identity does not have. The `last-applied-configuration` annotation is
  never used: it was stale on the live Deployment (it named image `:dev`).
- **Tool B reports both images.** `desired_image` from the Deployment
  template, `running_image` and `image_id` from the pod, copied verbatim.
  The tag names a commit and the digest proves what ran.
- **Tool C reports container age as well as pod age.** On demo the pod is
  older than its container by about two days, because the container
  restarted. Restart count, current state, waiting reason (for example
  CrashLoopBackOff) and the last termination are included. A terminating
  pod is visible through its deletion time.
- **The redaction rule grew.** The `caller (interim, unconfirmed):` line in
  `llm_brain.py` starts with `caller (`, not `caller:`, so prefixes include
  both forms. Parsing happens first and the rule is applied to the
  message, because the prefix sits after the loguru header. Any line that
  cannot be parsed is dropped and counted, never kept, because a traceback
  continuation can carry caller text. Masking also covers Twilio SIDs and
  already-masked numbers, and hides the last four digits too.
- **The live logs are mostly health probes.** About ten `/healthz` access
  lines a minute fill any short tail, so the first live run kept 1 line of
  100. Access lines are now a recognised format: client address never
  stored, query string cut, status an integer. Healthy probes are counted
  with first, last and largest gap. Failed probes are kept. The log window
  is the last hour, with a ceiling of 5,000 lines, and the cap of 100
  applies to kept lines.
- **Dropped lines carry `{reason, timestamp}` only.** No call ID was
  added: the `caller:` lines do not carry one, getting one means changing
  the live app, and a Twilio SID is a lookup key to the call record.
  Revisit if an incident shows the need.
- **The conversation filter is a blocklist on message prefixes.** An
  allowlist of source modules was rejected: `llm_brain`, `mouth` and the
  third-party modules log both conversation and errors triage needs. The
  known gap is another logger printing caller text under a different
  prefix. A person reads a sample of kept lines before trusting it
  unattended.
- **The last live hour held no app log lines at all** on either host. That
  is consistent with a quiet hour and with a service that stopped logging,
  so absence of lines must not be reported as absence of errors.

## Check question

If a log line says `caller: my name is John and my number is
519-555-0148`, what should the evidence file contain from that line,
and what should it record instead? (Answer: nothing from the line
itself, and a count of one dropped line.)

## One sentence summary

Unit 2 adds deploy identity, pod status and an hour of logs to the evidence
Unit 1 collects, through a read-only identity, with caller speech removed
and every line read accounted for.
