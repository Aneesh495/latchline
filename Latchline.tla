----------------------------- MODULE Latchline -----------------------------
EXTENDS Naturals, FiniteSets

CONSTANTS Workers, MaxAttempts, Fenced
VARIABLES phase, epoch, owner, held, published

vars == <<phase, epoch, owner, held, published>>
NoWorker == "no-worker"

Init ==
    /\ phase = "ready"
    /\ epoch = 0
    /\ owner = NoWorker
    /\ held = [w \in Workers |-> 0]
    /\ published = 0

Claim(w) ==
    /\ phase = "ready"
    /\ epoch < MaxAttempts
    /\ phase' = "leased"
    /\ epoch' = epoch + 1
    /\ owner' = w
    /\ held' = [held EXCEPT ![w] = epoch + 1]
    /\ UNCHANGED published

Expire ==
    /\ phase = "leased"
    /\ phase' = "ready"
    /\ owner' = NoWorker
    /\ UNCHANGED <<epoch, held, published>>

Commit(w) ==
    /\ phase = "leased"
    /\ held[w] > 0
    /\ (~Fenced \/ (w = owner /\ held[w] = epoch))
    /\ phase' = "published"
    /\ published' = held[w]
    /\ UNCHANGED <<epoch, owner, held>>

Next ==
    \/ \E w \in Workers : Claim(w) \/ Commit(w)
    \/ Expire

Spec == Init /\ [][Next]_vars

TypeOkay ==
    /\ phase \in {"ready", "leased", "published"}
    /\ epoch \in 0..MaxAttempts
    /\ owner \in Workers \cup {NoWorker}
    /\ held \in [Workers -> 0..MaxAttempts]
    /\ published \in 0..MaxAttempts

PublicationIsCurrent ==
    IF phase = "published" THEN published = epoch ELSE published = 0

=============================================================================
