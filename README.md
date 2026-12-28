# Latchline

An executable TLA+ model of result publication in a retryable job queue.
When a lease expires, its original worker can still finish after another
worker has taken the job. A lease expiry is not a cancellation message.

This first model isolates one job, two workers and three attempt epochs.
The unfenced control permits a stale worker's result to become visible.
The fenced model allows publication only by the current owner and epoch.
The check is bounded and does not prove liveness or generalize to an
unbounded production queue.

## Try it: a worker loses its lease

From a clean checkout with Python 3, create a new demonstration database
in a temporary directory and run the following commands:

```sh
db="$(mktemp -d)/authority.db"
python3 scripts/authority_cli.py "$db" init
python3 scripts/authority_cli.py "$db" claim ingest worker-a
python3 scripts/authority_cli.py "$db" expire ingest
python3 scripts/authority_cli.py "$db" claim ingest worker-b
# A stale completion returns exit 1 and leaves durable state unchanged.
python3 scripts/authority_cli.py "$db" commit ingest worker-a 1
python3 scripts/authority_cli.py "$db" commit ingest worker-b 2
python3 scripts/authority_cli.py "$db" ack ingest worker-b 2
python3 scripts/authority_cli.py "$db" status
```

Every invocation opens a fresh connection. The final JSON shows ingest
published by worker-b with token 2 and acknowledged; index remains ready.
This is a bounded, local authority demonstration, not a production queue.
See the installed gallery below for reproducible scenarios and independent
model certification.

## Check an operational history

An installed `latchline-history history.json` checks whether completed
authority calls admit a legal serial execution. The input includes initial
and final durable snapshots, each command and actual receipt, and start/end
times from the same monotonic clock. Array order is not assumed to be the
execution order.

Capture a history against a disposable SQLite file with the installed
`latchline-capture` command. Save this versioned plan as `plan.json`:

```json
{
  "version": 1,
  "batches": [
    [{"action": "claim", "job": "index", "worker": "worker-a"}],
    [{"action": "commit", "job": "index", "worker": "worker-b", "token": 1}],
    [{"action": "commit", "job": "index", "worker": "worker-a", "token": 1}]
  ]
}
```

```sh
latchline-capture plan.json history.json
```

The installed experiment gallery also runs without authoring a plan:

```sh
latchline-capture --list-examples
latchline-capture --show-example stale-worker > custom-plan.json
# Edit custom-plan.json, then validate its structure without executing commands.
latchline-capture --validate-plan custom-plan.json
latchline-capture --example stale-worker stale-history.json
latchline-history stale-history.json --explain
# A customized capture can also verify its original plan.
latchline-capture custom-plan.json custom-history.json
latchline-history custom-history.json --plan custom-plan.json --explain
```

| Experiment | What to inspect in the verified witness |
| --- | --- |
| `competing-claims` | Exactly one worker claims the job; the other is rejected by phase. The winner is not fixed. |
| `independent-jobs` | Both workers claim, commit and acknowledge distinct jobs. Interleavings may differ. |
| `stale-worker` | An expired owner and obsolete epoch each fail; the new owner commits and repeated acknowledgement changes nothing. |

With `--plan`, verification also checks the fresh initial state, exact
command coverage in capture-array order, and each inter-batch barrier.
The witness respects those barriers even when clock samples tie. The
report binds the supplied plan's canonical JSON SHA-256, batch sizes and
operation count. The plan verifies consistency, not provenance or the
authenticity of the recorded calls. Use the same plan when certifying a
trace with TLC and replaying it offline.

To compare two executions of an identical plan without conflating
scheduler variation with a model violation:

```sh
latchline-capture --show-example competing-claims > race.json
latchline-capture race.json first.json
latchline-capture race.json second.json
latchline-history first.json --compare second.json --plan race.json
```

Both input histories must independently admit a legal serial witness and
match the plan, including its barriers. The comparison aligns commands by
plan position (including duplicate commands), lists indices with changed
receipt snapshots, and reports changed durable leaf fields in the final
state. For competing claims, the same worker may win twice, or the owner
and both claim results may differ. Neither outcome establishes a
scheduler bias. Witness orders are possible serializations, not observed
physical schedules. Clock values across captures are not compared.
The default comparison uses the Python model only. To compare with two
separately saved TLC witnesses, certify each capture first and replay both
traces offline:

```sh
latchline-history first.json --plan race.json --tlc-jar "$TLC_JAR" --trace-output first-trace.json
latchline-history second.json --plan race.json --tlc-jar "$TLC_JAR" --trace-output second-trace.json
latchline-history first.json --compare second.json --plan race.json --compare-traces first-trace.json second-trace.json
```

The resulting `trace-replayed-comparison` means both supplied witnesses
matched their respective captures under the offline replay checks. It is
not a new TLC execution or proof of the provenance of either file; two
valid traces may contain identical states when the outcomes agree.

To summarize a cohort of repeated executions of the same plan:

```sh
latchline-capture race.json third.json
latchline-history first.json --cohort second.json third.json --plan race.json
```

The model verifies every capture before emitting a report. The report groups
exact observed receipts (including intermediate snapshots) and final states,
ignoring absolute clock samples and arbitrary witness selection. It includes
per-operation applied/rejected counts and zero-based capture indices. Up to
1,000 captures are accepted; an identical full capture document, including a
copy or alias, is refused rather than counted twice. These are descriptive
counts of supplied captures, not estimates of scheduler probabilities or proof
of independent runs. Cohort mode does not independently invoke TLC. To
replay one previously certified witness for each capture, supply the traces
in the same order as the capture files:

```sh
latchline-history third.json --plan race.json --tlc-jar "$TLC_JAR" --trace-output third-trace.json
latchline-history first.json --cohort second.json third.json --plan race.json --cohort-traces first-trace.json second-trace.json third-trace.json
```

A `trace-replayed-cohort` report is emitted only after every witness replays.
Missing, reused (including hard links), or incompatible trace files reject
the entire cohort. Valid traces for equivalent outcomes may have identical
content; offline replay does not establish provenance or freshness and does
not run TLC again.

All three plans are packaged into the wheel, use at most twelve completed
calls, and are exercised through the installed capture, TLC certification
and offline trace-replay CLIs in release verification. They use fresh
temporary databases and never replace an existing output.

Each batch contains one or more commands executed by independent authority
CLI processes; batches run sequentially, but commands in a batch may
interleave. For example, put two competing claims in the same batch to
observe one successful and one rejected claim. A single parent clock
records every completed call's interval, including process start and result
collection. The captured array retains plan order; the checker derives
a legal witness independently. The tool validates the entire plan before
starting, creates and removes its own temporary database, and atomically
writes the verified history without replacing an existing output. It does
not touch an existing application database or create an audit log for it.
An incomplete or inconsistent run produces no new history file.

```sh
latchline-history history.json
# {"version": 1, "serial_order": [0, 1, 2]}
latchline-history history.json --tlc-jar /path/to/tla2tools.jar
# {"version": 1, "serial_order": [0, 1, 2], "tlc_certified": true}
```

The wrong-owner rejection is still a completed call. Tampering with its
receipt, leaving out a state change, or providing impossible real-time
ordering makes the check fail with exit status 2. A successful result is
one witness order of the supplied operations, not proof that the log is
complete or authentic. The 12-call bound applies to each history. All
operations must have completed; recovery of an interrupted call is
covered separately by the process-exit tests and TLA+ restart model.
The optional TLC certificate starts at the model's original initial state,
searches for the supplied initial snapshot, then checks every guard,
receipt and final snapshot along the selected order. It fails closed if
TLC cannot reach the terminal witness. This is a model-reachability proof,
not evidence that the actual database followed the model's prefix.

To inspect the actual TLC search path, add
`--trace-output history-proof.json` to the TLC invocation. The JSON contains
the model's initial state, any reachability prefix, the chosen serial
history and the final sentinel. Latchline replays every exported transition
against the independent reference model before saving it. The destination
must not already exist; failures never replace a previous proof. The trace
is not an attestation of operational log authenticity.

Reuse a saved trace on a machine without Java or TLC:

```sh
latchline-history history.json --trace-input history-proof.json
```

The verifier recomputes the deterministic serial order from the supplied
history, checks real-time precedence and receipts, and replays the entire
saved path against the reference model. A successful result contains
`trace_replayed: true`, not `tlc_certified: true`: no fresh TLC search
was run. A missing, malformed or mismatched trace is rejected, with no
success receipt. This is an offline consistency check, not authentication
of the file's origin, and requires the corresponding history and model
version. The input option cannot be combined with TLC or trace export.

Inspect the witness without changing the default proof receipt:

```sh
latchline-history history.json --explain
latchline-history history.json --trace-input history-proof.json --explain
```

The optional `explanation` section includes the selected serial order and
one row per completed call. Each row identifies the original input index,
command, model-derived guard reason (such as `owner`, `token` or `phase`),
and full before/after durable snapshots. Successful operations that leave
the entire durable record unchanged are labeled `applied-no-change`. A
rejected operation is always unchanged, but is not the same as an
idempotent successful operation. Times are nanosecond offsets from the
earliest supplied start; `must_follow` lists the input indices with strictly
earlier completion. These intervals include launch and receipt collection,
not exact lock-acquisition timestamps. The chosen serial order is a legal
witness, not a claim to reconstruct the real scheduler order. Guard reasons
are inferred from the model at that witness state, not recorded errors
from the original processes. If verification or optional trace replay
fails, no explanation is emitted. An empty history has a null clock origin
and no rows.

For a schema-valid history with no legal serial order, inspect the failed
search separately:

```sh
latchline-history history.json --diagnose
```

A rejected history still exits with status 2. The optional diagnostic JSON
contains `kind: no-legal-serial-order`, the longest receipt-matching prefix
found across all reachable memoized nodes, the count of searched nodes, the
snapshot after that prefix, and the reported final snapshot. For each
remaining call it lists unexecuted real-time or supplied plan predecessors;
otherwise it compares the expected receipt (with model guard reason) to
the observed one. A complete prefix with `final_matches: false` isolates
a final snapshot discrepancy. A partial prefix can itself match the final
snapshot but still leave impossible observations. Ties select the first
longest prefix in input-index traversal order. This is one illustrative
dead end, not a claim that every failed prefix has those same blockers.
The bounded search does not establish independent initial reachability,
history authenticity, or a TLC proof on rejection. Malformed input and
invalid plan coverage still produce no diagnostic JSON, and a rejected
history cannot write a TLC trace. A successful history keeps the usual
proof format even with `--diagnose`.

## Verification

Run the safety checks, fault controls and reachability witnesses
with Java and TLC (the verified build is identified below):

```sh
sh scripts/check.sh /path/to/tla2tools.jar
```

The fenced model explores 57 distinct states and checks publication and retry
acknowledgement separately.
The original unfenced control fails because an earlier attempt can commit.
The owner-only control uses one worker, so it demonstrates a different failure:
the worker can reclaim the job and then deliver an older completion from its
previous attempt. Matching the worker identity alone lets that completion win.

Every completion now carries the immutable epoch it received when claiming the
job. Checking that token together with the current owner avoids relabeling an
old completion with the worker's newest lease. The script expects
`PublicationIsCurrent` to fail for both controls, not just a nonzero process exit.
After publication, a duplicate completion from the winning worker and epoch
can be acknowledged without publishing again. Completions for old attempts
cannot be acknowledged as successful. The loose replay control allows them and
must violate `AckMatchesPublication`; the separate reachability witness
requires a real `AckRetry` step so the safety check cannot pass vacuously.
Acknowledgement is modeled separately from external side effects.

### Retry budget

An expired lease reopens the job only when an attempt remains. Expiring
the final lease sets the explicit `exhausted` state, clears the owner and
leaves publication and acknowledgement unchanged. Completion, retry
acknowledgement and claim are all disabled in that state. A worker may
still finish the final attempt *before* it expires.

`MissingExhaustion` restores the old behavior and leaves an unclaimable job
marked ready. It must fail `AttemptBudgetAccounted`. `ExhaustionWitness`
produces a real trace ending in exhaustion under the intended policy; its
deliberately false `NoExhaustionReached` invariant is used only as an
existence test. The witness does not prove that all schedules exhaust the
job, since completion and stuttering are also possible.

### Replay an exported trace

The check script also uses Python 3 to replay TLC's JSON traces. To inspect
the stale-acknowledgement example separately:

```sh
(cd scripts/latchline/models && java -cp /path/to/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE \
  -metadir /tmp/latchline-states -dumpTrace json /tmp/latchline-replay.json \
  -config LooseReplay.cfg Latchline.tla)
# TLC exits nonzero on the intentional invariant violation above.
python3 scripts/replay.py LooseReplay /tmp/latchline-replay.json
```

The replay recomputes each transition and rejects missing, reordered, or
inconsistent states. It returns 0 when the trace reaches exactly the
chosen profile's expected outcome, not when the model itself is safe.
Replay is scoped to these six bounded profiles and the pinned TLC export
shape. It verifies the supplied execution, not coverage of all executions;
the fenced model check is still required for that bounded coverage.

### Check isolation across two jobs

The same check command also runs the finite two-job projection,
with two attempt slots per job and two workers. Each action identifies its
target job. TLC checks that the entire record of every other job is
unchanged, including its current attempt, publication and acknowledgement.

* **PairIsolated** explores the bounded interleavings with per-job fencing.
* **PairCrossExpiry** deliberately makes an expiry reset non-target records.
  TLC must reject it even though each affected job record is locally valid.
* **PairMixedWitness** deliberately denies the mixed outcome in which one
  job exhausts its attempts and another acknowledges a committed result.
  TLC must find that outcome; the denial is not a safety requirement.

This is a projection of the one-job model: it keeps just the current or
winning token per job and records acknowledgement as a Boolean. The
single-job configurations still exercise delivery of previously issued
tokens and preserve the six existing CLI trace profiles. The pair check
does not model timing, fairness, or interactions with a real queue.

Export and independently replay either two-job trace:

```sh
(cd scripts/latchline/models && java -cp /path/to/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE \
  -metadir /tmp/latchline-pair-states -dumpTrace json /tmp/latchline-pair.json \
  -config PairCrossExpiry.cfg LatchlinePair.tla)
# TLC exits nonzero on the deliberate isolation failure.
python3 scripts/replay_pair.py PairCrossExpiry /tmp/latchline-pair.json
```

The replay recomputes each full job record and rejects forged changes,
including changes to a non-target record that appear in both copies of
the trace snapshot. The faulty profile must produce its first isolation
violation on the final action. The witness profile must preserve
isolation and end with exhaustion and acknowledged publication in
different jobs. Replaying one execution complements the model check;
it does not establish state-space coverage on its own.

### Cancellation racing completion

The cancellation extension reuses the original single-job actions and adds a
terminal transition while a lease is active. When cancellation wins, ownership
is cleared without deleting the issued attempt tokens. The job cannot be
claimed, expired, completed or acknowledged again. If a fenced completion wins
first, its publication is not revoked by this model's cancellation operation.
Cancellation of an unleased job, delivery of cancellation to a worker, external
side effects and wall-clock ordering are outside this extension.

`CancelFenced` checks 71 reachable states, including the entire job record
remaining unchanged after cancellation. `CancelLateFinish` deliberately permits
a correctly issued current token to publish after cancellation; it must fail
the **action** property `CancellationTerminal`, even though publication's epoch
is correct. `CancelWitness` must reach a cancelled state with an issued token,
demonstrating that the safety property is not passing because cancellation is
unreachable. The same check script runs all three profiles; the trace CLI
independently replays the two intentionally failing executions:

```sh
(cd scripts/latchline/models && java -cp /path/to/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE \
  -metadir /tmp/latchline-cancel-states -dumpTrace json /tmp/latchline-cancel.json \
  -config CancelLateFinish.cfg LatchlineCancel.tla)
# The deliberately broken profile should exit 13.
python3 scripts/replay.py CancelLateFinish /tmp/latchline-cancel.json
```

### Cancel one job without cancelling its siblings

The two-job cancellation projection extends the earlier two-job model. Each
active lease can be cancelled; the target record becomes immutable while the
other job can still claim, complete, expire or acknowledge its own attempts.
The complete write-footprint invariant also protects siblings that are already
published or exhausted.

`PairCancelIsolated` checks 545 reachable states. `PairCrossCancel` is the
negative control: clearing a sibling's otherwise valid active lease during
cancellation must violate job isolation. `PairCancelWitness` requires a
cancelled job and an acknowledged publication on another job to coexist,
so the check cannot pass by disabling cancellation or completion. The
independent pair replay checks both counterexamples, including the exact
record of the sibling. The projection still does not model a real queue
or prove unbounded liveness.

### Durable authority across process restart

`LatchlineRestart.tla` separates process availability from the durable lease
and publication record. Claims, expirations, commits and retry acknowledgments
are disabled while offline. A crash or restart cannot alter any durable field;
the model permits repeated outages. `RestartLostPublication.cfg` deliberately
forgets a completed result and checks that the authority transition property
rejects it. `RestartWitness.cfg` checks reachability of publication, an outage
before acknowledgment, recovery and successful retry. These are bounded model
checks of atomic durable transitions, not tests of an actual filesystem or
network protocol. The trace checker independently recomputes every successor.

Run the complete suite with `sh scripts/check.sh /path/to/tla2tools.jar`.

### Retry after a lost completion response

The delivery extension distinguishes the atomic durable publication/effect
from a volatile outbound response and the worker's observed completion.
Network drops and crashes can discard a pending response without undoing
the effect. A retry presenting the winning worker and token reconstructs
the response without applying the effect again. Repeated delivery is permitted;
exactly-once delivery is not claimed.

`DeliveryOnce` checks 324 reachable states with one effect per committed job
and no responses before publication. `DeliveryDuplicate` deliberately repeats
the effect on retry; TLC rejects it in four transitions. `DeliveryWitness`
reaches a successful response after claim, commit, crash with an undelivered
response, recovery and retry. The independent trace checker rejects altered
effect counts and delivery state. Its direct tests also exercise a stale token,
a drop, repeated delivery and commands attempted offline.

```sh
(cd scripts/latchline/models && java -cp /path/to/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE \
  -metadir /tmp/latchline-delivery -dumpTrace json /tmp/latchline-delivery.json \
  -config DeliveryDuplicate.cfg LatchlineDelivery.tla)
# Intentional invariant violation: TLC exits 12.
python3 scripts/replay_delivery.py DeliveryDuplicate /tmp/latchline-delivery.json
```

This is a finite, single-job abstraction with atomic durability assumed.
It neither implements a database transaction nor guarantees exactly-once
external side effects, transport delivery or progress during unlimited outages.

### Cancellation persists after a crash

The cancellation-delivery composition treats cancellation as part of durable
authority. A cancelled lease can survive arbitrarily many modeled outages;
neither the old winning token nor a token from an earlier lease can apply
an effect after cancellation. A completion that wins before cancellation
still supports the normal lost-response retry path.

`CancelDeliveryDurable` checks 366 reachable states. The deliberately faulty
`CancelDeliveryLost` profile reconstructs an old lease during restart and
violates the terminal-authority action property in four transitions.
`CancelDeliveryWitness` reaches recovery with cancellation intact, also in
four transitions. Separate direct trace-checker tests demonstrate that the
faulty recovery re-enables the previous attempt, while the correct model
rejects that attempt after repeated restarts and leaves the effect count zero.

```sh
(cd scripts/latchline/models && java -cp /path/to/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE \
  -metadir /tmp/latchline-cancel-delivery -dumpTrace json /tmp/latchline-cd.json \
  -config CancelDeliveryLost.cfg LatchlineCancelDelivery.tla)
# Intentional action-property violation: TLC exits 13.
python3 scripts/replay_cancel_delivery.py CancelDeliveryLost /tmp/latchline-cd.json
```

The ordering is a model of a single atomic authority record, not a clock,
database durability guarantee, or implementation of cancellation delivery
to a running worker. Earlier individual and pair profiles are unchanged.

### Independent per-job recovery

`LatchlinePairRestart` composes two labelled job authority records with a
service-wide outage. Service actions can change only their own job record;
crash and recovery must preserve both complete records, including the
cancelled lease's epoch and the sibling's publication and acknowledgement.
The service is unavailable while offline. Repeated outages are allowed.

`PairRestartDurable` explores 1,154 reachable states with no property failure.
`PairRestartReset` deliberately loses a published sibling's record when a
cancelled job is recovered, violating the durable-authority action property
after six transitions. `PairRestartWitness` reaches cancellation and a
separate publication, an outage, recovery, and the publication's retry
acknowledgement in seven transitions. Both traces are independently replayed,
including every complete job record and the action arguments. Direct tests
reject stale or wrong-worker commands, service attempted offline, and changes
to the sibling's persisted record.

This bounded projection assumes atomic durable updates and does not establish
real filesystem durability or liveness under arbitrary failure. All earlier
profiles remain unchanged.

### Run your own recovery scenario

The version-1 scenario format is a small JSON command list for the bounded
two-job model. It supports claim, expire, cancel, commit, ack, crash and
recover; every command declares whether its model guard should allow it.
A rejected command leaves the complete state unchanged. Invalid commands
(unknown names or jobs, malformed tokens, extra fields) are input errors,
not successful negative tests.

```sh
python3 scripts/scenario.py run examples/recovered-pair.json > receipt.json
python3 scripts/scenario.py verify examples/recovered-pair.json receipt.json
```

The included scenario cancels ingest, publishes index, crashes, rejects a
request while offline, recovers, rejects the cancelled worker's late
completion, then acknowledges index's original publication. The receipt
records every command and complete successor state, including rejected
commands. Verification recomputes all states and rejects modified or missing
records; an unexpected outcome exits 2 without emitting a success receipt.
The test suite also converts the actual TLC recovery witness into scenario
commands and compares every successor with TLC's trace.

A rejected command means a specific model guard was disabled. Structural or
internal model errors invalidate the entire receipt, even when rejection was
expected. A failure inside the transition evaluator is not evidence that a
policy correctly rejected a command.

This is a runnable scenario harness for the model, not a real queue service
or storage engine. Jobs and workers are fixed to the two named model values,
and attempt tokens are integers 1 and 2. The TLA+ model and its bounded
exhaustive check remain the authority for the safety properties.

The independent scenario checker compares a receipt against the actual TLA+
transition relation rather than another invocation of the Python replay.

```sh
python3 scripts/scenario_tlc.py /path/to/tla2tools.jar examples/recovered-pair.json receipt.json
```

It generates a deterministic, finite TLC schedule whose steps invoke the
existing model actions. Rejected commands must be disabled according to
TLA+'s `ENABLED` operator; otherwise the check fails. An enabled retry may
leave the authority unchanged and is still an applied command. Every
complete state is compared with the receipt. A deliberate terminal witness
is reached only after the final state has been checked, so an unexpectedly
disabled action cannot silently end the check early. Invalid receipts,
guard disagreements and missing terminal witnesses exit nonzero. This
checks the supplied bounded schedule, not all possible schedules; the
eight exhaustive model checks still run independently.

### Transactional authority demonstration

The optional SQLite adapter stores the two bounded job records and last
modified job as one versioned authority record. It uses an immediate
transaction to serialize reading, validating and updating the record, with
SQLite full synchronization. Availability is a property of the scenario
runner, not a field in the authority database; simulated outage closes the
connection and recovery opens the existing database without reinitializing it.
The adapter validates the exact version-1 schema, singleton row, JSON field
uniqueness, types, per-phase field combinations, and last-modified job on
every authority read. Invalid records are rejected rather than silently
reinitialized or repaired; update attempts fail before modifying them.
These checks reject out-of-model records, but cannot detect a change that
replaces a record with another valid state. They are not authentication
or a general database-integrity guarantee.

```sh
python3 scripts/sqlite_store.py examples/recovered-pair.json authority.db > persisted.json
python3 scripts/scenario_tlc.py /path/to/tla2tools.jar examples/recovered-pair.json persisted.json
```

Use a new database path for each scenario. The full receipt is identical to
the pure model replay and is independently checked against TLC. Tests exit
a real subprocess before COMMIT (the old record survives) and after COMMIT
but before returning a response (the publication survives; a later
acknowledgement succeeds). A cancelled sibling remains unchanged. Duplicate
acknowledgements are idempotent; stale leases and malformed commands are
rejected. This demonstrates process-exit recovery on one local SQLite
database. It does not test power failure, filesystem faults, distributed
consensus, external side effects, or exactly-once processing in production.

The coverage test starts with a newly initialized authority database and
explores every reachable durable record by applying actual service commands.
For each of the 545 records, it forks a closed database file and tries all
24 syntactically valid service commands, then closes and reopens the resulting
database before comparing its complete durable record to the reference.
The 13,080 bounded command cases include 1,520 applied commands (136 leave
the durable record unchanged) and 11,560 guard rejections. The expected
coverage counts are pinned to detect missed cases. The full check also exports
all 1,154 reachable states of the independent TLC PairRestartDurable model,
projects away the two volatile fields, and compares the exact set of 545
durable records against reopened SQLite records. Equal counts alone cannot
pass that comparison; the dump reader rejects malformed records and duplicate
full states. The reference replay shares the adapter's transition logic, so
the exhaustive command test checks transactional persistence and integration;
the independent set comparison checks reachable durable states. A second TLC
certificate checks the observed result for every record and command: rejections
must be disabled, and applied commands must be enabled and have exactly the
observed durable successor. This includes enabled no-change acknowledgments,
which a transition graph could omit. False guard and false successor controls
must fail at their respective invariants. This establishes bounded online
service-edge agreement, not unbounded production behavior or all I/O faults.

For a small interactive demonstration rather than an entire predetermined
scenario, use the operational CLI. Each invocation reopens the same local
database and emits a versioned JSON receipt with the actual durable state.
Initialization is explicit and refuses existing paths; status and commands
never create or initialize a missing or unversioned database.

```sh
python3 scripts/authority_cli.py demo.db init
python3 scripts/authority_cli.py demo.db claim index worker-a
python3 scripts/authority_cli.py demo.db explain
python3 scripts/authority_cli.py demo.db commit index worker-a 1
python3 scripts/authority_cli.py demo.db ack index worker-a 1
python3 scripts/authority_cli.py demo.db status
```

Exit status 0 means initialization, read, or applied command; 1 means a
valid command was rejected by the model guard (with a JSON receipt); 2
means invalid input, storage, or model error (diagnostic on stderr).
A command's outcome and state are determined inside the same serialized
transaction, so competing claims cannot both succeed. A repeated enabled
acknowledgement may be applied without changing the record. Initialization
uses exclusive creation; if initialization fails, inspect the remaining file
rather than automatically replacing it. The CLI remains limited to the fixed
two jobs, two workers and two attempt tokens of the bounded model.

The contention suite starts independent processes with open SQLite connections,
then releases them together. It checks conflicting commit, expiry, cancellation,
reclaim and sibling acknowledgement/claim operations. Each receipt and the
reopened durable record must match at least one serial execution of the bounded
model, consistent with observed invocation and completion times. This checks
the sampled histories, not all possible concurrent schedules. Two more
process tests interrupt a writer immediately before or after its commit while
a sibling writer is attempting another transaction. They check the sibling
receipt, the reopened durable state, and the retry/acknowledgement outcome.
These are abrupt process exits, not simulated exceptions or power-loss tests.

`explain` reads one consistent SQLite snapshot using a read-only connection
and lists all 24 concrete service commands. Each entry contains the command,
its outcome (`applied`, `applied-no-change`, or `rejected`), and a rejection
reason (`phase`, `owner`, `token`, or `attempt-limit`) when applicable.
The diagnostic uses the same transition function as execution; it is not a
reservation or a promise that an action will still be enabled in a later
transaction. A concurrently uncommitted write does not appear in its report.
A malformed or missing database produces an error, not a fabricated
catalogue. The exhaustive integration test compares every prediction against
the actual SQLite transaction result over all 545 reachable durable records.


### Installable local demonstration

The checked-in TLA+ modules and configurations now live in
`scripts/latchline/models/`; the Python package includes the identical files.
The source entry points in `scripts/` remain available. The package uses only
the Python standard library at runtime. Build and install the wheel into a
fresh environment from a clean checkout:

```sh
python3 -m pip wheel --no-deps --no-build-isolation --wheel-dir dist .
python3 -m venv .venv
.venv/bin/python -m pip install --no-index --no-deps dist/latchline-0.2.0-py3-none-any.whl
.venv/bin/latchline demo.db init
.venv/bin/latchline demo.db claim index worker-a
.venv/bin/latchline demo.db status
.venv/bin/latchline-scenario run examples/recovered-pair.json > receipt.json
.venv/bin/latchline-scenario verify examples/recovered-pair.json receipt.json
.venv/bin/latchline-persist examples/recovered-pair.json scenario.db > persisted.json
.venv/bin/latchline-certify /path/to/tla2tools.jar examples/recovered-pair.json persisted.json
python3 scripts/check_package.py dist/latchline-0.2.0-py3-none-any.whl /path/to/tla2tools.jar
```

Building without isolation requires setuptools (68 or later) and wheel
already installed. Java and an official TLA+ Tools jar are required only for
the independent TLC certification and full formal check, not for the local
authority or scenario replay. Obtain TLC from the upstream
[TLA+ Tools releases](https://github.com/tlaplus/tlaplus/releases). The exact
pinned jar is the explicit December 27, 2026 republished v1.8.0 asset
(artifact ID 949717512, 4,515,185 bytes), upstream revision
`52a6ba2d8259ab43c365cc525d4f36e4da2986c9`, SHA-256
`660e7b331afbf57249801377f8352d12d953c838bf94e1dedd6b4c42bc6766c8`, and maintainer release-note SHA-1
`125b1b2e65ce3d6568a7a0d4b6305f3b64ecd23b`. The release metadata was published at
2026-12-27T01:50:02Z. Before running Java, the build checks the fixed
size, SHA-256, corroborating SHA-1 and exact manifest X-Git-Revision.
The previous December 24 pin was revision `cc8aa015febd8504d74f19b475da489848af9de9`
and SHA-256 `9b36e67cd0e1200c7c9cb7cb33ee3b23ace9df55d15e90a9a939f04a5a771ea1`; its historical artifacts are unchanged.
The earlier preview used revision `7c00e6c4f31e587b17fdd8a9a619ddd150d2bd6e`
and SHA-256 `b6cd3c359d6b9f5ee8af6699fb8e0e87606cbbff644954fbe79fd8f4b68da6f7`;
its historical artifacts are unchanged. The upstream tag is mutable, so
future digest changes must fail closed and be investigated explicitly.
The wheel intentionally does not distribute the upstream jar or its bundled
dependencies; upstream licensing applies to that separate download. No
claim is made about other TLC export formats without rerunning checks.

The package check compares every bundled model and configuration byte
against the source, installs the actual wheel without network dependency
resolution in a fresh virtual environment, and exercises all four command
interfaces from a directory outside the repository. It includes rejection
of both an invalidly altered replay receipt and an invalid certification.

### Architecture and release candidates

See [architecture and assurance boundaries](docs/architecture.md) for the state
machine, transaction flow and exact limitations of each verification layer.
For a release candidate, use the pinned official
[TLA+ Tools v1.8.0 download](https://github.com/tlaplus/tlaplus/releases/tag/v1.8.0)
and a clean Git checkout with Python 3.12, setuptools 84.2.1 and wheel 0.48.0
(the locally verified build toolchain), Java 21, Git and tar.

```sh
python3 scripts/release.py /path/to/tla2tools.jar /tmp/latchline-candidate
(cd /tmp/latchline-candidate && sha256sum -c SHA256SUMS)
```

The output path must be new and outside the checkout. The script checks the
official jar digest, builds independent source archives and wheels twice from
the exact committed tree, compares their digests, then runs the full source
check from the extracted archive and the installed wheel verification. It
records the exact commit, tree, toolchain and artifact digests. The
candidate includes `verification.txt`, the actual detached source and installed
wheel check output; it is hashed by both the receipt and checksum manifest.
The report includes timings and need not be byte-identical across runs.
From the trusted checkout or a downloaded copy of the verification script,
verify a candidate without executing any of its downloaded code:

```sh
python3 scripts/verify_candidate.py /tmp/latchline-candidate \
  "$(git rev-parse HEAD)" "$(git rev-parse HEAD^{tree})"
```

The verifier independently reconstructs the Git tree from archive contents
and file modes. Use expected IDs from a trusted source; checksums and
self-reported test output do not establish publisher authenticity. This is a
locally verified release candidate, not an attestation or evidence of a
published GitHub release. The jar is not included in either artifact.

The included read-only-permissions CI workflow runs the same candidate build
and uploads its verified outputs as run artifacts. Hosted execution and
retention are distinct from publication of a versioned release.

### Explore the installed scenario gallery

The package includes three authored scenarios. List them or export any one
as a normal scenario file, then run and verify the complete receipt.

```sh
latchline-scenario example
latchline-scenario example same-worker-retry > retry.json
latchline-scenario run retry.json > retry-receipt.json
latchline-scenario inspect retry.json retry-receipt.json
latchline-persist retry.json retry.db > retry-persisted.json
latchline-certify /path/to/tla2tools.jar retry.json retry-persisted.json
```

The timeline first recomputes and verifies the entire receipt. If it has been
altered, the command fails without outputting a misleading partial report.
Durable changes are separate from volatile availability changes. Rejected
orders and applied idempotent acknowledgements are both state-preserving,
but are deliberately displayed as different outcomes.

For example, the same-worker retry case includes:

```text
04 commit(ingest, worker-a, 1) | rejected | no change
05 commit(ingest, worker-b, 2) | rejected | no change
10 ack(ingest, worker-a, 2) | applied | no change
```

The first stale token is rejected even though the claiming worker is still the
same; the next command has the current epoch but the wrong worker. The retry
acknowledgement is enabled without changing a previously acknowledged record.

The `exhausted-pair` example demonstrates a terminal exhausted retry budget,
a second job publishing successfully on its final attempt before expiry, and
recovery that preserves publication. The `recovered-pair` example shows
cancellation racing a late completion alongside a sibling's publication and
outage recovery. All three are exercised through pure replay, real SQLite
transactions, installed package entry points, and actual TLA+ guard and state
certification. The text timeline is a verified replay, not a TLC certificate;
the certification command is separate.

### JSON document inputs

Scenario, capture-plan and history/trace verification commands read regular JSON files only. Named pipes, directories and other special files are rejected instead of waiting for a writer. Symlinks to regular files remain supported.

For a separate bounded diagnostic of attempted calls (including failed or timed
out calls and later batches that never start), use
`python -m latchline.capture --attempt-report PLAN.json` after installing the
package. It measures wrapper wall-clock duration, not only transaction time.
A failed or incomplete capture returns a diagnostic report and a nonzero exit;
it never emits a verified history artifact. Unstarted calls have no observed
duration. A completed history still needs the independent serial-order witness.

### Bounded admission capacity

The native `LatchlineCapacity` TLA+ profile composes the durable restart model
with a global limit on active leases and a per-worker limit. The three labelled
jobs, two workers and two attempt epochs are exhaustively checked with global
capacity two and worker capacity one. Publication, expiry and cancellation
free active capacity; restarting alone does not. Separate profiles remove each
guard individually and require a counterexample; an intentionally false
saturation invariant demonstrates that reaching the bound is possible. The
independent state enumerator compares the entire reachable state set against
the TLC dump and replays each trace. Run these checks with the normal
`sh scripts/check.sh PATH_TO_TLA2TOOLS`. This is a finite formal model, not
a claim that the SQLite authority CLI currently enforces admission quotas.

#### Native bounded admission schedule

The installed `latchline-capacity` CLI executes real TLA+ transitions and returns
one state and admission verdict per command, including rejections. It does not
simulate the admission decision in Python. Given the same pinned TLC jar:

```sh
latchline-capacity example > capacity.json
latchline-capacity run "$TLC_JAR" capacity.json
````

The example fills two active leases, rejects global and per-worker contention,
restarts without freeing capacity, expires a lease, then finishes and acknowledges
a publication. Input is strictly versioned JSON with at most 128 commands, three
labelled jobs, two workers and two attempts; arbitrary TLA+ expressions are not
accepted. The witness must reach the terminal sentinel after every command and
satisfy the native model's state and guard-agreement invariants. The receipt is
a finite model execution, not evidence of a live distributed queue or of SQLite
admission enforcement. The existing two-job authority schema remains unchanged.

### A durable capacity journal

The separate finite capacity profile can persist individual native decisions in a local SQLite database. It does not change the legacy authority database format. Use the exact pinned TLC jar documented above:

```sh
latchline-capacity-journal capacity.db init
latchline-capacity-journal capacity.db append "$TLC_JAR" '{"action":"claim","job":"ingest","worker":"worker-a"}'
latchline-capacity-journal capacity.db append "$TLC_JAR" '{"action":"claim","job":"index","worker":"worker-a"}'
latchline-capacity-journal capacity.db verify "$TLC_JAR"
```

The second claim is rejected by the native worker-capacity guard, and that decision is recorded. Each append serializes writers with a SQLite immediate transaction, runs TLC over the entire bounded command history, verifies the saved prefix and atomically persists the new receipt. Failed or inconsistent native replay rolls back. The journal binds the exact model/configuration and tool artifact. This is an intentionally small 128-command demonstration, with full-prefix replay cost per operation; it is not a production job queue or a performance claim.

#### Atomic batches and bounded work

Use `latchline-capacity-journal capacity.db append-batch "$TLC_JAR" batch.json`
with the same version-1 schedule schema, containing only new commands.
The batch obtains a single SQLite writer transaction, replays the combined
bounded history through TLC once, checks the already committed prefix, and
stores all resulting decisions together. A native rejected command is an
explicit auditable outcome, not a transaction failure; malformed commands or
failed prefix verification abort the entire batch. Concurrent batches cannot
interleave. The 128-command bound applies to the entire journal, not each
individual append. Native regression coverage compares all 128 labeled
outcomes with an independent scalar oracle, exercises actual competing
writers, and measures prefix replay, commit and reopen at 1, 8, 32, 64 and
128 commands. Timing includes actual Java startup and is machine-specific;
this remains a finite demonstration, not a throughput guarantee.

#### Native atomic publication protocol

`LatchlineCapacityJournal.tla` separately models the publication boundary
for a fixed nine-command schedule. Every possible bounded batch endpoint,
partial advance, abort, and commit is explored. The durable snapshot remains
private during advancement; committing publishes the whole target prefix and
aborting restores the previous prefix. The model includes negative controls
for early publication and loss of an already committed prefix on abort, plus
non-vacuity witnesses that actual commits and partial aborts after an earlier
commit occur. The native reached state set and all four traces are checked
against an independent enumerator of complete labeled snapshots. This is a
bounded abstract protocol proof, not a proof of SQLite's implementation or
arbitrary distributed crashes. The separate installed journal tests exercise
the real transaction implementation and all 128 command positions.

Run the guarded protocol profile from a clean source checkout (use an absolute
path to the pinned official TLC jar):

```sh
cd scripts/latchline/models
java -cp "$TLC_JAR" tlc2.TLC -noGenerateSpecTE -workers 1 -config CapacityJournal.cfg LatchlineCapacityJournal.tla
```

The release verification also runs every negative and non-vacuity control.

### Capacity expansion source candidate (0.2.0)

The bounded capacity profile includes native TLA+ three-job admission and
an executable finite schedule, a separate SQLite journal whose decisions
come from the pinned native model, atomic command batches up to the documented
128-command cap, and a fixed nine-command publication/rollback model with
independent reachable-state verification. Existing authority profiles remain
available. The packaged checks exercise exact native receipts, two competing
writers, tampered identity/prefix refusal, reopening, and complete installed
batch replay. These are bounded model and implementation checks, not a proof
of arbitrary distributed execution or production throughput. The older public
0.1.0 preview is separate from this candidate; verify the exact source and wheel
with the documented clean-checkout command before publication.
