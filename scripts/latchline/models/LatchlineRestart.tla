-------------------------- MODULE LatchlineRestart --------------------------
EXTENDS Latchline

CONSTANT LosePublication
VARIABLES online, interruptedPublication

durable == vars
restartVars == <<phase, epoch, owner, issued, published, replay,
                 online, interruptedPublication>>

RestartInit ==
    /\ Init
    /\ online = TRUE
    /\ interruptedPublication = FALSE

\* The authority record is durable. A process outage only disables traffic.
\* In the faulty profile a crash loses a committed result, even though the
\* worker's attempt token was accepted before the outage.
Crash ==
    /\ online
    /\ online' = FALSE
    /\ interruptedPublication' = (interruptedPublication \/
         (phase = "published" /\ replay = <<NoWorker, 0>>))
    /\ IF LosePublication /\ phase = "published"
          THEN /\ phase' = "ready"
               /\ owner' = NoWorker
               /\ published' = 0
               /\ replay' = <<NoWorker, 0>>
               /\ UNCHANGED <<epoch, issued>>
          ELSE UNCHANGED durable

Recover ==
    /\ ~online
    /\ online' = TRUE
    /\ UNCHANGED <<durable, interruptedPublication>>

RestartClaim(w) ==
    /\ online
    /\ Claim(w)
    /\ UNCHANGED <<online, interruptedPublication>>

RestartExpire ==
    /\ online
    /\ Expire
    /\ UNCHANGED <<online, interruptedPublication>>

RestartCommit(w, token) ==
    /\ online
    /\ Commit(w, token)
    /\ UNCHANGED <<online, interruptedPublication>>

RestartAck(w, token) ==
    /\ online
    /\ AckRetry(w, token)
    /\ UNCHANGED <<online, interruptedPublication>>

RestartNext ==
    \/ \E w \in Workers : RestartClaim(w)
    \/ \E w \in Workers, token \in 1..MaxAttempts : RestartCommit(w, token)
    \/ \E w \in Workers, token \in 1..MaxAttempts : RestartAck(w, token)
    \/ RestartExpire
    \/ Crash
    \/ Recover
RestartSpec == RestartInit /\ [][RestartNext]_restartVars

RestartTypeOkay ==
    TypeOkay /\ online \in BOOLEAN /\ interruptedPublication \in BOOLEAN

\* A change in process availability must not roll back durable authority,
\* including the fencing epoch and the publication record.
DurableAcrossAvailability == online' # online => UNCHANGED durable
RestartPreservesAuthority == [][DurableAcrossAvailability]_restartVars

\* Positive witness: publish, crash before an acknowledgement, recover,
\* then accept a retry. A model that simply disables service cannot pass.
NoRecoveredAcknowledgment ==
    ~(online /\ interruptedPublication /\ replay # <<NoWorker, 0>>)
=============================================================================
