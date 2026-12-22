------------------------- MODULE LatchlinePairCancel -------------------------
EXTENDS LatchlinePair

CONSTANT CrossJobCancel

\* Cancellation is scoped to the active lease's job. The negative control
\* mistakenly resets the sibling records as part of cancelling one job.
Cancel(j) ==
    /\ jobs[j].phase = "leased"
    /\ LET after == [jobs EXCEPT ![j].phase = "cancelled",
                                 ![j].owner = NoWorker]
       IN jobs' = IF CrossJobCancel
                  THEN [k \in Jobs |-> IF k = j THEN after[k] ELSE InitialJob]
                  ELSE after
    /\ lastJob' = j

CancelNext == Next \/ \E j \in Jobs : Cancel(j)
CancelSpec == Init /\ [][CancelNext]_vars

CancelTypeOkay ==
    /\ lastJob \in Jobs \cup {NoJob}
    /\ jobs \in [Jobs -> [
        phase : {"ready", "leased", "published", "exhausted", "cancelled"},
        epoch : 0..MaxAttempts, owner : Workers \cup {NoWorker},
        published : 0..MaxAttempts, acked : BOOLEAN]]

CancelledClean == \A j \in Jobs :
    jobs[j].phase = "cancelled" => jobs[j].epoch > 0

\* Other jobs may still move. A cancelled job record itself is immutable.
CancelledRecordsUnchanged == \A j \in Jobs :
    jobs[j].phase = "cancelled" => jobs'[j] = jobs[j]
CancellationTerminal == [][CancelledRecordsUnchanged]_vars

\* Reachability witness: one cancelled job coexists with an acknowledged
\* publication on another job. This invariant is intentionally false.
NoCancelledSiblingAck ==
    ~(\E j,k \in Jobs : j # k /\ jobs[j].phase = "cancelled" /\ jobs[k].acked)

=============================================================================
