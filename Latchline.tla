----------------------------- MODULE Latchline -----------------------------
EXTENDS Naturals, FiniteSets

CONSTANTS Workers, MaxAttempts, Fenced, CheckEpoch, CheckReplay, TerminalExpiry
VARIABLES phase, epoch, owner, issued, published, replay

vars == <<phase, epoch, owner, issued, published, replay>>
NoWorker == "no-worker"

Init ==
    /\ phase = "ready"
    /\ epoch = 0
    /\ owner = NoWorker
    /\ issued = [w \in Workers |-> {}]
    /\ published = 0
    /\ replay = <<NoWorker, 0>>

Claim(w) ==
    /\ phase = "ready"
    /\ epoch < MaxAttempts
    /\ phase' = "leased"
    /\ epoch' = epoch + 1
    /\ owner' = w
    /\ issued' = [issued EXCEPT ![w] = @ \cup {epoch + 1}]
    /\ UNCHANGED <<published, replay>>

Expire ==
    /\ phase = "leased"
    /\ phase' = IF TerminalExpiry /\ epoch = MaxAttempts
                THEN "exhausted" ELSE "ready"
    /\ owner' = NoWorker
    /\ UNCHANGED <<epoch, issued, published, replay>>

\* The completion carries the token captured at claim time, not the
\* worker's latest token. A worker can already own a newer attempt.
Commit(w, token) ==
    /\ phase = "leased"
    /\ token \in issued[w]
    /\ (~Fenced \/ (w = owner /\ (~CheckEpoch \/ token = epoch)))
    /\ phase' = "published"
    /\ published' = token
    /\ UNCHANGED <<epoch, owner, issued, replay>>

\* Record an accepted retry without reopening publication. Rejected retries
\* leave the model unchanged. One recorded pair per state is sufficient
\* to check all choices of delivery, including repeated identical retries.
AckRetry(w, token) ==
    /\ phase = "published"
    /\ token \in issued[w]
    /\ (~CheckReplay \/ (w = owner /\ token = published))
    /\ replay' = <<w, token>>
    /\ UNCHANGED <<phase, epoch, owner, issued, published>>

Next ==
    \/ \E w \in Workers : Claim(w)
    \/ \E w \in Workers, token \in 1..MaxAttempts : Commit(w, token)
    \/ \E w \in Workers, token \in 1..MaxAttempts : AckRetry(w, token)
    \/ Expire

Spec == Init /\ [][Next]_vars

TypeOkay ==
    /\ phase \in {"ready", "leased", "published", "exhausted"}
    /\ epoch \in 0..MaxAttempts
    /\ owner \in Workers \cup {NoWorker}
    /\ issued \in [Workers -> SUBSET (1..MaxAttempts)]
    /\ published \in 0..MaxAttempts
    /\ replay \in (Workers \cup {NoWorker}) \X (0..MaxAttempts)

PublicationIsCurrent ==
    IF phase = "published" THEN published = epoch ELSE published = 0

AckMatchesPublication ==
    replay = <<NoWorker, 0>> \/
        (phase = "published" /\ replay = <<owner, published>>)

\* Deliberately false in the reachability witness, so the positive
\* safety check cannot pass by disabling all retry acknowledgements.
NoRetryAcknowledged == replay = <<NoWorker, 0>>

\* A ready job always has a retry available. Exhaustion is terminal and
\* must have consumed the entire budget without publishing a result.
AttemptBudgetAccounted ==
    /\ (phase = "ready" => epoch < MaxAttempts)
    /\ (phase = "exhausted" => (epoch = MaxAttempts /\ owner = NoWorker))

\* Used only as a reachability witness, not a production invariant.
NoExhaustionReached == phase # "exhausted"

=============================================================================
