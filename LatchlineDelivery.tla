-------------------------- MODULE LatchlineDelivery --------------------------
EXTENDS Latchline

CONSTANT DuplicateEffect
VARIABLES online, pending, delivered, crashLostResponse, effects

deliveryVars == <<vars, online, pending, delivered, crashLostResponse, effects>>

DeliveryInit ==
    /\ Init
    /\ online = TRUE
    /\ pending = FALSE
    /\ delivered = FALSE
    /\ crashLostResponse = FALSE
    /\ effects = 0

DeliveryClaim(w) ==
    /\ online
    /\ Claim(w)
    /\ UNCHANGED <<online, pending, delivered, crashLostResponse, effects>>

DeliveryExpire ==
    /\ online
    /\ Expire
    /\ UNCHANGED <<online, pending, delivered, crashLostResponse, effects>>

\* Atomic publication includes the durable application effect. Only the
\* outbound response is volatile; the worker may not have seen it yet.
DeliveryCommit(w, token) ==
    /\ online
    /\ Commit(w, token)
    /\ pending' = TRUE
    /\ effects' = effects + 1
    /\ UNCHANGED <<online, delivered, crashLostResponse>>

\* Reconstruct the response from the winning token without repeating the
\* application effect. The faulty profile reapplies it on every retry.
DeliveryRetry(w, token) ==
    /\ online
    /\ ~pending
    /\ AckRetry(w, token)
    /\ pending' = TRUE
    /\ effects' = IF DuplicateEffect THEN effects + 1 ELSE effects
    /\ UNCHANGED <<online, delivered, crashLostResponse>>

Deliver ==
    /\ online /\ pending
    /\ pending' = FALSE
    /\ delivered' = TRUE
    /\ UNCHANGED <<vars, online, crashLostResponse, effects>>

Drop ==
    /\ online /\ pending
    /\ pending' = FALSE
    /\ UNCHANGED <<vars, online, delivered, crashLostResponse, effects>>

DeliveryCrash ==
    /\ online
    /\ online' = FALSE
    /\ pending' = FALSE
    /\ crashLostResponse' = (crashLostResponse \/ (pending /\ ~delivered))
    /\ UNCHANGED <<vars, delivered, effects>>

DeliveryRecover ==
    /\ ~online
    /\ online' = TRUE
    /\ UNCHANGED <<vars, pending, delivered, crashLostResponse, effects>>

DeliveryNext ==
    \/ \E w \in Workers : DeliveryClaim(w)
    \/ \E w \in Workers, token \in 1..MaxAttempts : DeliveryCommit(w, token)
    \/ \E w \in Workers, token \in 1..MaxAttempts : DeliveryRetry(w, token)
    \/ DeliveryExpire
    \/ Deliver
    \/ Drop
    \/ DeliveryCrash
    \/ DeliveryRecover

DeliverySpec == DeliveryInit /\ [][DeliveryNext]_deliveryVars

DeliveryTypeOkay ==
    /\ TypeOkay
    /\ online \in BOOLEAN
    /\ pending \in BOOLEAN
    /\ delivered \in BOOLEAN
    /\ crashLostResponse \in BOOLEAN
    /\ effects \in Nat

EffectExactlyOnce == effects = (IF phase = "published" THEN 1 ELSE 0)
ResponseIsCommitted == (pending \/ delivered) => phase = "published"
OfflineHasNoPending == ~online => ~pending

\* Witness a lost response before first delivery, followed by a retry
\* that returns the already committed result to the worker.
NoRecoveredDelivery == ~(crashLostResponse /\ delivered)
=============================================================================
