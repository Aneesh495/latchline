--------------------------- MODULE LatchlineCancel ---------------------------
EXTENDS Latchline

CONSTANT AcceptLateAfterCancel

\* Cancellation linearizes only while a lease is active. It is terminal,
\* not an expiry or an informal request to the running worker.
Cancel ==
    /\ phase = "leased"
    /\ phase' = "cancelled"
    /\ owner' = NoWorker
    /\ UNCHANGED <<epoch, issued, published, replay>>

\* Negative control: checking only an issued current token is insufficient
\* once a cancellation has won. Reintroduce that bug in a separate profile.
LateCommit(w, token) ==
    /\ AcceptLateAfterCancel
    /\ phase = "cancelled"
    /\ token \in issued[w]
    /\ token = epoch
    /\ phase' = "published"
    /\ owner' = w
    /\ published' = token
    /\ UNCHANGED <<epoch, issued, replay>>

CancelNext ==
    \/ Next
    \/ Cancel
    \/ \E w \in Workers, token \in 1..MaxAttempts : LateCommit(w, token)

CancelSpec == Init /\ [][CancelNext]_vars

CancelTypeOkay ==
    /\ phase \in {"ready", "leased", "published", "exhausted", "cancelled"}
    /\ epoch \in 0..MaxAttempts
    /\ owner \in Workers \cup {NoWorker}
    /\ issued \in [Workers -> SUBSET (1..MaxAttempts)]
    /\ published \in 0..MaxAttempts
    /\ replay \in (Workers \cup {NoWorker}) \X (0..MaxAttempts)

CancelledClean ==
    phase = "cancelled" =>
        /\ epoch > 0
        /\ owner = NoWorker
        /\ published = 0
        /\ replay = <<NoWorker, 0>>

\* Every field remains unchanged once cancellation has won.
CancelStaysCancelled == phase = "cancelled" => UNCHANGED vars
CancellationTerminal == [][CancelStaysCancelled]_vars

\* Deliberately false in a separate positive reachability profile.
NoCancelledReached == phase # "cancelled"

=============================================================================
