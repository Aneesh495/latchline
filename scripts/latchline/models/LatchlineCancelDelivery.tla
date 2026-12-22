----------------------- MODULE LatchlineCancelDelivery -----------------------
EXTENDS LatchlineDelivery, LatchlineCancel

CONSTANT LoseCancellation
VARIABLE cancelInterrupted

cdVars == <<deliveryVars, cancelInterrupted>>
CDInit == DeliveryInit /\ cancelInterrupted = FALSE

CDClaim(w) == DeliveryClaim(w) /\ UNCHANGED cancelInterrupted
CDExpire == DeliveryExpire /\ UNCHANGED cancelInterrupted
CDCommit(w, token) == DeliveryCommit(w, token) /\ UNCHANGED cancelInterrupted
CDRetry(w, token) == DeliveryRetry(w, token) /\ UNCHANGED cancelInterrupted
CDDeliver == Deliver /\ UNCHANGED cancelInterrupted
CDDrop == Drop /\ UNCHANGED cancelInterrupted

CDCancel ==
    /\ online
    /\ Cancel
    /\ UNCHANGED <<online, pending, delivered, crashLostResponse, effects, cancelInterrupted>>

CDCrash ==
    /\ DeliveryCrash
    /\ cancelInterrupted' = (cancelInterrupted \/ phase = "cancelled")

\* The faulty recovery restores the old lease from its issued token,
\* forgetting that cancellation was committed before the process stopped.
CDRecover ==
    /\ ~online
    /\ online' = TRUE
    /\ IF LoseCancellation /\ phase = "cancelled"
          THEN /\ phase' = "leased"
               /\ owner' = CHOOSE w \in Workers : epoch \in issued[w]
               /\ UNCHANGED <<epoch, issued, published, replay>>
          ELSE UNCHANGED vars
    /\ UNCHANGED <<pending, delivered, crashLostResponse, effects, cancelInterrupted>>

CDNext ==
    \/ \E w \in Workers : CDClaim(w)
    \/ \E w \in Workers, token \in 1..MaxAttempts : CDCommit(w, token)
    \/ \E w \in Workers, token \in 1..MaxAttempts : CDRetry(w, token)
    \/ CDExpire
    \/ CDCancel
    \/ CDDeliver
    \/ CDDrop
    \/ CDCrash
    \/ CDRecover

CDSpec == CDInit /\ [][CDNext]_cdVars

CDTypeOkay ==
    /\ CancelTypeOkay
    /\ online \in BOOLEAN
    /\ pending \in BOOLEAN
    /\ delivered \in BOOLEAN
    /\ crashLostResponse \in BOOLEAN
    /\ effects \in Nat
    /\ cancelInterrupted \in BOOLEAN

\* Availability can change after cancellation, but the durable authority
\* and application effect cannot. The old issued worker token is retained
\* as history, not a license to publish.
CDTerminalStep == phase = "cancelled" => UNCHANGED <<vars, effects>>
CDCancellationTerminal == [][CDTerminalStep]_cdVars

\* The correct model must actually reach a recovered cancelled job.
NoRecoveredCancellation == ~(online /\ phase = "cancelled" /\ cancelInterrupted)
=============================================================================
