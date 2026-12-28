--------------------------- MODULE LatchlineCapacity -------------------------
EXTENDS LatchlinePairRestart, FiniteSets

CONSTANTS GlobalLimit, WorkerLimit, SkipGlobal, SkipWorker

ActiveLeases == {j \in Jobs : jobs[j].phase = "leased"}
WorkerLeases(w) == {j \in ActiveLeases : jobs[j].owner = w}

CapClaim(j,w) ==
    /\ (SkipGlobal \/ Cardinality(ActiveLeases) < GlobalLimit)
    /\ (SkipWorker \/ Cardinality(WorkerLeases(w)) < WorkerLimit)
    /\ PRClaim(j,w)

CapNext ==
    \/ \E j \in Jobs :
          \/ \E w \in Workers : CapClaim(j,w)
          \/ PRExpire(j)
          \/ PRCancel(j)
          \/ \E w \in Workers, token \in 1..MaxAttempts : PRCommit(j,w,token)
          \/ \E w \in Workers, token \in 1..MaxAttempts : PRAck(j,w,token)
    \/ PRCrash
    \/ PRRecover

CapSpec == PRInit /\ [][CapNext]_prVars
GlobalCapacity == Cardinality(ActiveLeases) <= GlobalLimit
WorkerCapacity == \A w \in Workers : Cardinality(WorkerLeases(w)) <= WorkerLimit

\* Deliberately false on the guarded profile: reaching the limit is legal.
NoSaturation == Cardinality(ActiveLeases) < GlobalLimit
=============================================================================
