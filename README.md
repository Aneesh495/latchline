# Latchline

An executable TLA+ model of result publication in a retryable job queue.
When a lease expires, its original worker can still finish after another
worker has taken the job. A lease expiry is not a cancellation message.

This first model isolates one job, two workers and three attempt epochs.
The unfenced control permits a stale worker's result to become visible.
The fenced model allows publication only by the current owner and epoch.
The check is bounded and does not prove liveness or generalize to an
unbounded production queue.

Run the positive check and both negative controls together with Java and official TLC 1.8.0:

```sh
sh scripts/check.sh /path/to/tla2tools.jar
```

The fenced model explores 43 distinct states and satisfies both invariants.
The original unfenced control fails because an earlier attempt can commit.
The owner-only control uses one worker, so it demonstrates a different failure:
the worker can reclaim the job and then deliver an older completion from its
previous attempt. Matching the worker identity alone lets that completion win.

Every completion now carries the immutable epoch it received when claiming the
job. Checking that token together with the current owner avoids relabeling an
old completion with the worker's newest lease. The script expects
`PublicationIsCurrent` to fail for both controls, not just a nonzero process exit.
The model does not yet represent duplicate acknowledgements or external side
effects.
