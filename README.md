# Incident triage agent: Units 1 and 2

Read-only evidence for CanAnswer. See SPEC.md for the whole plan and the
hard boundaries. There is no model and no MCP server yet.

- Unit 1, `collector.py`: fetches two health endpoints and grades what it
  saw. No credential.
- Unit 2, `log_reader.py`, `k8s_reader.py`, `live_collector.py`: deploy,
  pod and log evidence from the cluster through a read-only identity. It
  grades nothing.

Sections below cover Unit 1 first, then Unit 2.

## How to run

```bash
cd ~/workspace/incident-triage-agent

# Both hosts, JSON to the terminal
python3 collector.py

# Both hosts, and keep the evidence
python3 collector.py --output runs/2026-12-11-health.json

# One host, shorter timeout
python3 collector.py --url https://cananswer.ca/healthz --timeout 3

# Tests, all fake responses, no network
python3 -m unittest discover -s tests -v
```

Python 3.11 or newer, standard library only, nothing to install.

Exit code is 0 only when every target is healthy, and 1 otherwise, so a
scheduler can branch on the code before parsing any JSON.

## What comes out

One JSON document: a schema version, a collection timestamp, and a list of
results. Each result pairs the evidence with the assessment drawn from it.

```json
{
  "evidence": {
    "url": "https://cananswer.ca/healthz",
    "collected_at": "2026-12-11T15:33:29Z",
    "latency_ms": 182.4,
    "http_status": 200,
    "fields": {"status": "ok", "database": {"ok": true, "bookings": 12}},
    "error": null
  },
  "assessment": {
    "state": "healthy",
    "reasons": ["http_status is 200", "status is 'ok'"]
  }
}
```

States: healthy, degraded (answering, but a named subsystem reports a
problem), down (unreachable or 5xx), unknown (answered in a way we cannot
honestly interpret, for example malformed JSON or a missing field).

## The concepts underneath

### Evidence is a record, and the document is a list of records

The core data structure is a dictionary with a fixed set of keys: url,
collected_at, latency_ms, http_status, fields, error. In data structures
terms this is a record, a bundle of named values that travel together. The
important choice is that the shape never changes. A timeout and a perfect
200 produce the same keys, with nulls where there is nothing to report.
That is what makes later units simple: code that reads evidence never has
to ask which version of the shape it got.

The full document is a list of these records, one per target, in the order
requested. A list fits because targets are a sequence we walk once, and
order is worth keeping. There is no lookup by key to optimize, so a hash
map of url to record would add machinery for nothing. If a later unit
stores thousands of runs and asks "show me this host last Tuesday", that
is when an index earns its place.

Fields inside a record are copied through an allowlist, which is a set
membership test: keep a key only if it is in the known set. The alternative,
a blocklist of fields to drop, fails open the day the server adds a new
sensitive field. An allowlist fails closed.

### Why collection and assessment are separate functions

`collect` touches the network and records observations. `assess` is a pure
function: same evidence in, same state out, no network, no clock, no
randomness. Three things fall out of that split.

1. Testing. Assessment rules can be tested with hand-written dictionaries,
   and collection with fake responses, so the test suite runs offline in
   milliseconds and never depends on the real site being up.
2. Re-grading history. If the rules improve next month, old evidence files
   can be run through the new `assess` and compared. If collection and
   grading were fused, the raw observation would be gone.
3. Honesty for the agent later. In Unit 4 a model will read evidence and
   propose a cause. Keeping observation separate from conclusion is what
   lets us check every claim the model makes against a record it did not
   write. An agent that both gathers and grades in one breath can invent
   the evidence for its own conclusion.

The assessment itself is a decision list: ordered checks, first match
wins, from most certain to least. A network error is checked before field
values because there are no fields to read. Unknown is a real answer, not
a failure: malformed JSON from a live server is not proof the service is
down, and calling it down would page a human for the wrong reason.

### Injectable opener

`collect` takes an `opener` argument that defaults to the real
`urllib.request.urlopen`. Tests pass a small fake function instead. This is
dependency injection in its smallest form: the function declares what it
needs, and the caller decides what satisfies it. No mocking library, no
patching globals.

## Limits of this unit

Health says what state, never what cause, and a healthy /healthz does not
prove a call can complete end to end. One run is one sample, not uptime.
Cumulative counters such as sms.failed are recorded but not graded, because
they count since boot.

## Unit 2: deploy, pod and log evidence

### How to run

One-time setup, by a person with admin access, through the SSH tunnel:

```bash
kubectl apply -f k8s/triage-reader-rbac.yaml
```

That creates a ServiceAccount `triage-reader` that can get and list pods,
pod logs, events and deployments in `default` and `client-demo`, and
nothing else. Build a kubeconfig from its token into
`~/.kube/config-triage-reader`. The token never goes into git or chat.
Revoke it with `kubectl -n default delete secret triage-reader-token`.

```bash
export TRIAGE_KUBECONFIG=~/.kube/config-triage-reader

# Both hosts
python3 live_collector.py --output runs/2026-12-21-live-evidence.json

# One host
python3 live_collector.py --target demo

# Tests, all offline
python3 -m unittest discover -s tests
```

Without `TRIAGE_KUBECONFIG` the collector refuses to run. It never falls
back to another credential.

Each target gets a `cluster_state` graded from its deployment and pods by
`cluster_assess.py` (logs are not part of the grade). The exit code is what
the run found, checked in this order:

- 1: a target is down or degraded. Page someone.
- 2: otherwise, a state is unknown or a source could not be collected. Look
  at the tool (for example the SSH tunnel), not the service.
- 0: every target healthy and every source collected.

A real finding wins, so a logs failure on one target never hides an outage
on another. `runs/` is gitignored because
evidence files describe real clients.

### What comes out

Per host: `deployment`, `pods`, `logs` and `errors`. A source that failed
is `None` with an entry in `errors`, and the others still run. Pods are
found with the Deployment's own selector. If the Deployment cannot be read
there is no selector, and pods are skipped, never fetched with a guessed
label.

### The concepts underneath

**Readers are pure functions.** `read_deployment`, `read_pods` and
`read_logs` take data and a `collected_at` string and return a record. They
never call kubectl or read the clock. `live_collector` injects both, the
same idea as the opener in Unit 1, so every reader is tested with fixtures.

**Wrong shape raises, missing fields are evidence.** Handing `read_pods` a
Deployment is a bug in the caller, so it raises ValueError. A pod with no
start time is a real state of a sick cluster, so it gives `None` and never
raises. An omitted replica count means 0, because Kubernetes leaves out
zero counts. Anything else unknown is `None`. Every record has the same
keys either way.

**A decision list with a safe default.** `classify_line` checks in order:
unparseable, then conversation, then healthy probe, then keep. A line that
cannot be parsed is dropped, because the part that cannot be read may be
what a caller said.

**Probe noise is counted, not stored.** The app logs every `/healthz`
request, about ten a minute (612 in the last live hour). Storing a record
per probe would bury the rare drops, and capping the list would push them
out. So healthy probes
get a summary: count, first, last and largest gap. The gap is the part
that matters, because ten silent minutes in the middle of the hour reads
as continuity if only first and last are shown. Failed probes are kept in
full as ordinary lines, with `status` as an integer field.

**Accounting.** Every line read ends up in exactly one place, and
`lines_read` equals the sum of those places. If a later change loses a
line, a test fails.

**Both a desired and a running image.** The Deployment says what should
run and the pod says what does. The tag names the commit, and the image ID
is the digest that proves what actually ran. Comparing them, and comparing
generation with observed generation, belongs where evidence is assembled,
not in either reader.

### Limits of Unit 2

- It grades nothing. Whether a pod is down or degraded is a later step.
- The last live run found no app log lines in the hour on either host. The
  evidence cannot say whether that is a quiet hour or a service that
  stopped logging. Do not read it as "no errors".
- Conversation filtering matches message prefixes, and masking covers
  phone-shaped digit runs and SIDs, not names or addresses. Read a sample
  of kept lines before trusting it unattended.
- `kubectl logs deployment/...` reads one pod.
- `capture_k8s_samples.py` produces the test fixtures. It copies only
  allowlisted fields. Fake the namespace, pod names, digests and
  condition messages before committing its output.

## Next unit

Unit 3: expose the Unit 1 and Unit 2 tools through an MCP server, so the
tool contract is standard: named tools, typed inputs, structured results.
The tools do not change, only the doorway.
