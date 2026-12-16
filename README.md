# Incident triage agent, Unit 1: evidence collector

Read-only health evidence for CanAnswer. See SPEC.md for the whole plan and
the hard boundaries. This unit has no model, no MCP server, and no
credential. It fetches two health endpoints and grades what it saw.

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

## Next unit

Unit 2: log and deploy tools. Read-only access to recent service logs, the
last deploy time and commit, and service status, returning structured
evidence in the same shape as Unit 1. The first design decision there is
the credential: a scoped read-only identity that can view logs and nothing
else, decided before any code uses it.
