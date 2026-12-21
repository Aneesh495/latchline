# Latchline

An executable TLA+ model of result publication in a retryable job queue.
When a lease expires, its original worker can still finish after another
worker has taken the job. A lease expiry is not a cancellation message.

This first model isolates one job, two workers and three attempt epochs.
The unfenced control permits a stale worker's result to become visible.
The fenced model allows publication only by the current owner and epoch.
The check is bounded and does not prove liveness or generalize to an
unbounded production queue.

Run the positive check and the negative control together with Java and official TLC 1.8.0:

```sh
sh scripts/check.sh /path/to/tla2tools.jar
```

The ordinary model currently explores 37 distinct states and satisfies both
invariants. In the negative control, worker A claims epoch 1, its lease expires,
worker B claims epoch 2, then worker A publishes its old result. The scripted
check requires this specific invariant violation rather than accepting any error.
The design does not rely on the worker observing expiry before completion.
