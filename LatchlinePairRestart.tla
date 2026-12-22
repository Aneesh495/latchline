------------------------- MODULE LatchlinePairRestart ------------------------
EXTENDS LatchlinePairCancel

CONSTANT ResetSiblingOnRecover
VARIABLES online, interruptedPair

prVars == <<jobs, lastJob, online, interruptedPair>>
PRInit == Init /\ online = TRUE /\ interruptedPair = FALSE

MixedPending ==
    \E j,k \in Jobs : j # k /\ jobs[j].phase = "cancelled"
                           /\ jobs[k].phase = "published" /\ ~jobs[k].acked

PRClaim(j,w) ==
    /\ online /\ Claim(j,w)
    /\ UNCHANGED <<online, interruptedPair>>
PRExpire(j) ==
    /\ online /\ Expire(j)
    /\ UNCHANGED <<online, interruptedPair>>
PRCancel(j) ==
    /\ online /\ Cancel(j)
    /\ UNCHANGED <<online, interruptedPair>>
PRCommit(j,w,token) ==
    /\ online /\ Commit(j,w,token)
    /\ UNCHANGED <<online, interruptedPair>>
PRAck(j,w,token) ==
    /\ online /\ AckRetry(j,w,token)
    /\ UNCHANGED <<online, interruptedPair>>

PRCrash ==
    /\ online
    /\ online' = FALSE
    /\ interruptedPair' = (interruptedPair \/ MixedPending)
    /\ UNCHANGED <<jobs, lastJob>>

\* Deliberate failure profile: recovering a cancelled job accidentally
\* resets all published sibling records, losing durable progress.
PRRecover ==
    /\ ~online
    /\ online' = TRUE
    /\ IF ResetSiblingOnRecover /\ MixedPending
          THEN jobs' = [j \in Jobs |-> IF jobs[j].phase = "published"
                                           THEN InitialJob ELSE jobs[j]]
          ELSE UNCHANGED jobs
    /\ UNCHANGED <<lastJob, interruptedPair>>

PRNext ==
    \/ \E j \in Jobs :
          \/ \E w \in Workers : PRClaim(j,w)
          \/ PRExpire(j)
          \/ PRCancel(j)
          \/ \E w \in Workers, token \in 1..MaxAttempts : PRCommit(j,w,token)
          \/ \E w \in Workers, token \in 1..MaxAttempts : PRAck(j,w,token)
    \/ PRCrash
    \/ PRRecover
PRSpec == PRInit /\ [][PRNext]_prVars

PRTypeOkay == CancelTypeOkay /\ online \in BOOLEAN /\ interruptedPair \in BOOLEAN
PRFrame == [][online' = online => OnlyTargetChanges]_prVars
PRCancellationTerminal == [][CancelledRecordsUnchanged]_prVars
PRDurableAuthority == [][online' # online => UNCHANGED <<jobs,lastJob>>]_prVars

\* Non-vacuity: the cancelled/published pair was present before an outage,
\* and the same durable publication is acknowledged after recovery.
NoRecoveredPair ==
    ~(online /\ interruptedPair /\
      \E j,k \in Jobs : j # k /\ jobs[j].phase = "cancelled" /\ jobs[k].acked)

=============================================================================
