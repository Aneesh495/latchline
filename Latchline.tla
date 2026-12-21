----------------------------- MODULE Latchline -----------------------------
EXTENDS Naturals, FiniteSets

CONSTANTS Workers, MaxAttempts, Fenced, CheckEpoch
VARIABLES phase, epoch, owner, issued, published

vars == <<phase, epoch, owner, issued, published>>
NoWorker == "no-worker"

Init ==
    /\ phase = "ready"
    /\ epoch = 0
    /\ owner = NoWorker
    /\ issued = [w \in Workers |-> {}]
    /\ published = 0

Claim(w) ==
    /\ phase = "ready"
    /\ epoch < MaxAttempts
    /\ phase' = "leased"
    /\ epoch' = epoch + 1
    /\ owner' = w
    /\ issued' = [issued EXCEPT ![w] = @ \cup {epoch + 1}]
    /\ UNCHANGED published

Expire ==
    /\ phase = "leased"
    /\ phase' = "ready"
    /\ owner' = NoWorker
    /\ UNCHANGED <<epoch, issued, published>>

\* The completion carries the token captured at claim time, not the
\* worker's latest token. A worker can already own a newer attempt.
Commit(w, token) ==
    /\ phase = "leased"
    /\ token \in issued[w]
    /\ (~Fenced \/ (w = owner /\ (~CheckEpoch \/ token = epoch)))
    /\ phase' = "published"
    /\ published' = token
    /\ UNCHANGED <<epoch, owner, issued>>

Next ==
    \/ \E w \in Workers : Claim(w)
    \/ \E w \in Workers, token \in 1..MaxAttempts : Commit(w, token)
    \/ Expire

Spec == Init /\ [][Next]_vars

TypeOkay ==
    /\ phase \in {"ready", "leased", "published"}
    /\ epoch \in 0..MaxAttempts
    /\ owner \in Workers \cup {NoWorker}
    /\ issued \in [Workers -> SUBSET (1..MaxAttempts)]
    /\ published \in 0..MaxAttempts

PublicationIsCurrent ==
    IF phase = "published" THEN published = epoch ELSE published = 0

=============================================================================
