# Latchline

An executable TLA+ model of result publication in a retryable job queue.
When a lease expires, its original worker can still finish after another
worker has taken the job. A lease expiry is not a cancellation message.

This first model isolates one job, two workers and three attempt epochs.
The unfenced control permits a stale worker's result to become visible.
The fenced model allows publication only by the current owner and epoch.
The check is bounded and does not prove liveness or generalize to an
unbounded production queue.

Run the safety checks, three fault controls and reachability witness with Java and official TLC 1.8.0:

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
Replay is scoped to these four bounded profiles and the pinned TLC export
shape. It verifies the supplied execution, not coverage of all executions;
the fenced model check is still required for that bounded coverage.
