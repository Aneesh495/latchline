# Architecture and assurance boundaries

Latchline is a deliberately finite authority system: two job names, two worker
names and at most two attempts per job in the persistent projection. Its TLA+
models are the specification; Python exposes the same transition vocabulary as
a playable local demonstration. It is not a distributed queue.

```mermaid
flowchart LR
  C[Operational CLI] --> A[Authority.execute]
  S[Scenario runner] --> A
  S --> P[Pure transition replay]
  A --> P
  A --> D[(SQLite singleton record)]
  P --> R[Versioned receipt]
  A --> R
  R --> T[Independent TLC schedule certificate]
  M[TLA+ modules and configurations] --> T
  M --> X[Exhaustive bounded model check]
  X --> E[Exact durable state set]
  D --> E
```

The record includes each job's phase, epoch, owner, published epoch and retry
acknowledgement, plus the identity of the last modified job. The availability
flag and outage witness are volatile model fields, not persisted authority.
The transition checks distinguish an enabled action that leaves state untouched
(e.g. a retry acknowledgement) from a rejected action.

## Lease state and terminal behavior

```mermaid
stateDiagram-v2
  [*] --> Ready
  Ready --> Leased: claim / epoch advances
  Leased --> Ready: expire / attempts remain
  Leased --> Exhausted: expire / final attempt
  Leased --> Cancelled: cancel
  Leased --> Published: commit / exact owner and epoch
  Published --> Published: acknowledge matching publication
```

A lease's identity is the complete job, worker, and epoch tuple. A stale token
cannot be relabelled with a newer epoch even when the worker identity matches.
Cancellation and exhaustion are terminal; a sibling's complete record is
untouched by another job's action. Publication is not a proof of an external
side effect, and acknowledgement is not an exactly-once delivery guarantee.

## Transaction path

```mermaid
sequenceDiagram
  participant CLI
  participant Authority
  participant SQLite
  CLI->>Authority: apply command with immutable token
  Authority->>SQLite: BEGIN IMMEDIATE
  Authority->>SQLite: read and validate schema + record
  Authority->>Authority: check guard, transition, invariants
  alt enabled
    Authority->>SQLite: store durable successor
  else rejected
    Note over Authority,SQLite: record unchanged
  end
  Authority->>SQLite: COMMIT
  Authority-->>CLI: outcome + complete durable record
```

The connection enables SQLite FULL synchronous mode and serializes read,
validation and update inside one transaction. A valid but rejected command
receives an unchanged record. A malformed command or invalid database causes a
diagnostic instead of an implicit reset. A process halted before COMMIT leaves
the original record; after COMMIT but before returning a response, the record
contains the committed publication. Tests exercise both process-exit boundaries.
The final receipt is emitted only after the transaction returns. This is
local process-exit durability, not a simulation of power loss or storage
hardware faults.

## What each verification layer establishes

| Layer | Evidence | Does not establish |
| --- | --- | --- |
| Exhaustive TLA+ check | All reachable states in each pinned finite profile satisfy its stated invariants and action properties | Unbounded correctness, fairness or liveness |
| Deliberate controls and witnesses | Exact failure property or designated reachable outcome, plus independently replayed trace | Safety of deliberately broken profiles |
| Pure Python replay | Complete trace and receipt transitions are internally consistent | Independent proof of the model |
| SQLite command coverage | 545 reopened durable records × 24 commands, guard and successor checks | Every production interleaving or independent transition semantics |
| SQLite contention histories | Four synchronized multi-process races, matching every receipt and the final durable state to a legal real-time-respecting serial order | Exhaustive scheduling or arbitrary process counts |
| SQLite contention crash controls | Abrupt writer exit before and after commit during a sibling write, checking exact receipt, durable record and retry | Power loss, storage corruption or arbitrary crash timing |
| TLC state projection | Exact equality of all 545 durable records from both implementations | Equality of every transition edge or real I/O fault behavior |
| TLC edge certificate | All 13,080 observed online SQLite outcomes and durable successor records checked against actual model action enabledness and successor uniqueness | Offline service calls or unbounded I/O faults |
| TLC scenario certificate | Each declared applied/rejected command matches the actual TLA+ action/guard, with a terminal witness | All schedules beyond that bounded scenario |
| TLC history certificate | Exact initial model reachability, witness-order guards, full receipts and final snapshot | Completeness or authenticity of the observed history |
| Wheel/archive smoke | A detached consumer can install the package, use all five CLIs, and certify a real receipt | Hosted CI or an independently published release |

The state model is finite so each check is repeatable, its coverage denominator
is explicit, and a regression can be replayed. Extending the system to
arbitrary jobs, wall-clock leases, multiple processes or durable external
effects requires new model obligations and tests, not just larger limits.

## Operational history verification

The SQLite boundary serializes writes, but concurrent callers can receive
responses in a different order from the database's serialization order.
The history verifier checks a completed observation against the same
bounded restart transition relation used by the authority.

Each operation contributes a closed interval on one monotonic clock, a
strict operational command, and the complete versioned receipt. A call
whose response precedes another call's invocation must precede it in the
witness. Equal time boundaries are treated conservatively as overlapping,
because the clock may not resolve the order.

The search state consists of a bit mask of already ordered operations and
the index of the last accepted receipt. That receipt uniquely determines
the next durable snapshot, so revisiting the same pair cannot change the
remaining search result. At most `1 + n * 2^(n-1)` search nodes are
possible for n completed calls. Each candidate checks its predecessor
mask, applies the model transition, and compares the entire receipt,
including strict JSON types. The final leaf must agree with the supplied
final durable snapshot. A rejected guard is represented as a no-change
transition and still participates in the order.

This bounds resources without relying on factorial permutation enumeration.
The verifier only accepts histories of at most 12 operations. It does not
claim to detect omitted calls, authenticate timestamps or snapshots, or
establish that arbitrary initial snapshots are historically reachable.
With `--tlc-jar`, an independent generated TLA+ module explores the
original `PRNext` relation starting at `PRInit` until it can enter the
selected serial witness from the exact initial snapshot. Each subsequent
step checks the actual model guard and full receipt. A final invariant
checks the supplied final snapshot; only a separate terminal sentinel
violation confirms that the whole witness was reached. An absent witness,
wrong guard or state, timeout, or unavailable TLC cannot produce success.
This validates model reachability, not the provenance of a real database.
The independent TLC state and edge checks cover the finite authority
domain; process-exit controls separately cover lost replies.


### Capture boundary and diagnostic witness

```mermaid
flowchart LR
    Plan["Bounded plan"] --> Parent["Capture parent: one monotonic clock"]
    Parent --> Calls["Independent authority CLI subprocesses"]
    Calls --> Db[("Disposable transactional SQLite")]
    Calls --> Log["Completed receipts with closed intervals"]
    Log --> Order["Search: serial order and complete receipt equality"]
    Order --> Report["Optional explain: guard reason and snapshots"]
    Order --> TLC["Optional TLC: reachable initial state and serial guards"]
    TLC --> Trace["Exported trace, independently replayed"]
    Trace --> Offline["Offline verifier"]
    Offline --> Report
```

The capture parent validates the whole plan before starting children and
waits for one batch to finish before launching the next. The database is
never an external user's existing authority. Successful capture publishes
a fresh history through a staged atomic link. The capture interval is
conservative: process setup and receipt collection are part of the window.

The explanation renderer follows the same verified serial witness and
replays each command against its preceding full snapshot. It confirms the
full receipt again, retains the model's guard reason for rejection, and
distinguishes a successful no-change operation from rejection. It exposes
the strict real-time predecessor indices and clock-relative intervals; it
does not choose an arbitrary timestamp to serve as a linearization point.
The report is diagnostic and opt-in, with no change to the default proof
receipt or the semantics of fresh TLC certification and offline replay.
A coherent report never establishes completeness or authenticity of the
underlying observation.


A repeated-plan cohort verifies each input separately and groups by canonical
JSON of all plan-indexed receipts and the final durable record. Complete
capture identity includes the intervals for accidental duplicate detection;
the outcome identity excludes them. Group membership is exact rather than
based solely on a final owner or chosen serialization. No statistical
independence or authenticated provenance is inferred from distinct inputs.
