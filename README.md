# Latchline

An executable TLA+ model of result publication in a retryable job queue.
When a lease expires, its original worker can still finish after another
worker has taken the job. A lease expiry is not a cancellation message.

This first model isolates one job, two workers and three attempt epochs.
The unfenced control permits a stale worker's result to become visible.
The fenced model allows publication only by the current owner and epoch.
The check is bounded and does not prove liveness or generalize to an
unbounded production queue.

Run the safety checks, four fault controls and two reachability witnesses
with Java and official TLC 1.8.0:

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
java -cp /path/to/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE \
  -metadir /tmp/latchline-states -dumpTrace json /tmp/latchline-replay.json \
  -config LooseReplay.cfg Latchline.tla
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
java -cp /path/to/tla2tools.jar tlc2.TLC -workers 1 -noGenerateSpecTE \
  -metadir /tmp/latchline-pair-states -dumpTrace json /tmp/latchline-pair.json \
  -config PairCrossExpiry.cfg LatchlinePair.tla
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
