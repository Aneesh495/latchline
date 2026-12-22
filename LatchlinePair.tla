--------------------------- MODULE LatchlinePair ---------------------------
EXTENDS Naturals

CONSTANTS Jobs, Workers, MaxAttempts, CrossJobExpiry
VARIABLES jobs, lastJob

vars == <<jobs, lastJob>>
NoWorker == "no-worker"
NoJob == "no-job"
InitialJob == [phase |-> "ready", epoch |-> 0, owner |-> NoWorker,
               published |-> 0, acked |-> FALSE]

Init ==
    /\ jobs = [j \in Jobs |-> InitialJob]
    /\ lastJob = NoJob

Claim(j, w) ==
    /\ jobs[j].phase = "ready"
    /\ jobs[j].epoch < MaxAttempts
    /\ jobs' = [jobs EXCEPT ![j].phase = "leased", ![j].owner = w,
                            ![j].epoch = @ + 1]
    /\ lastJob' = j

Expire(j) ==
    /\ jobs[j].phase = "leased"
    /\ LET phaseAfter == IF jobs[j].epoch = MaxAttempts
                         THEN "exhausted" ELSE "ready"
           after == [jobs EXCEPT ![j].phase = phaseAfter, ![j].owner = NoWorker]
       IN jobs' = IF CrossJobExpiry
                  THEN [k \in Jobs |-> IF k = j THEN after[k] ELSE InitialJob]
                  ELSE after
    /\ lastJob' = j

Commit(j, w, token) ==
    /\ jobs[j].phase = "leased"
    /\ jobs[j].owner = w
    /\ jobs[j].epoch = token
    /\ jobs' = [jobs EXCEPT ![j].phase = "published", ![j].published = token]
    /\ lastJob' = j

AckRetry(j, w, token) ==
    /\ jobs[j].phase = "published"
    /\ jobs[j].owner = w
    /\ jobs[j].published = token
    /\ jobs' = [jobs EXCEPT ![j].acked = TRUE]
    /\ lastJob' = j

Next ==
    \E j \in Jobs :
        \/ \E w \in Workers : Claim(j, w)
        \/ Expire(j)
        \/ \E w \in Workers, token \in 1..MaxAttempts : Commit(j, w, token)
        \/ \E w \in Workers, token \in 1..MaxAttempts : AckRetry(j, w, token)

Spec == Init /\ [][Next]_vars

TypeOkay ==
    /\ lastJob \in Jobs \cup {NoJob}
    /\ jobs \in [Jobs -> [
        phase : {"ready", "leased", "published", "exhausted"},
        epoch : 0..MaxAttempts, owner : Workers \cup {NoWorker},
        published : 0..MaxAttempts, acked : BOOLEAN]]

JobSafety ==
    \A j \in Jobs :
        LET s == jobs[j] IN
            /\ IF s.phase = "published" THEN s.published = s.epoch
               ELSE s.published = 0
            /\ (s.acked => s.phase = "published")
            /\ (s.phase = "ready" => s.epoch < MaxAttempts)
            /\ (s.phase = "exhausted" => s.epoch = MaxAttempts)
            /\ (s.phase \in {"leased", "published"} <=> s.owner \in Workers)

OnlyTargetChanges == \A k \in Jobs : k # lastJob' => jobs'[k] = jobs[k]
JobIsolation == [][OnlyTargetChanges]_vars

\* An intentionally false invariant used to obtain a positive TLC witness:
\* a completion retry was acknowledged for one labelled job while the
\* other exhausted its own attempts without publishing.
NoMixedOutcome ==
    ~(\E j,k \in Jobs : j # k /\ jobs[j].acked /\ jobs[k].phase = "exhausted")

=============================================================================
