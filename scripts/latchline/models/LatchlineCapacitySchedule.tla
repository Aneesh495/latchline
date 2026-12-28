------------------------- MODULE LatchlineCapacitySchedule -------------------------
EXTENDS LatchlineCapacity, Sequences

CONSTANT Schedule
VARIABLES pc, verdict

SchedVars == <<jobs, lastJob, online, interruptedPair, pc, verdict>>
CmdAction(cmd) ==
    CASE cmd.op = "claim" -> CapClaim(cmd.job, cmd.worker)
      [] cmd.op = "expire" -> PRExpire(cmd.job)
      [] cmd.op = "cancel" -> PRCancel(cmd.job)
      [] cmd.op = "commit" -> PRCommit(cmd.job, cmd.worker, cmd.token)
      [] cmd.op = "ack" -> PRAck(cmd.job, cmd.worker, cmd.token)
      [] cmd.op = "crash" -> PRCrash
      [] cmd.op = "recover" -> PRRecover
      [] OTHER -> FALSE

ClaimReason(cmd) ==
    IF ~online THEN "offline"
    ELSE IF jobs[cmd.job].phase # "ready" THEN "job-not-ready"
    ELSE IF jobs[cmd.job].epoch >= MaxAttempts THEN "attempt-limit"
    ELSE IF Cardinality(ActiveLeases) >= GlobalLimit THEN "global-capacity"
    ELSE IF Cardinality(WorkerLeases(cmd.worker)) >= WorkerLimit THEN "worker-capacity"
    ELSE "applied"

Reason(cmd) ==
    IF cmd.op = "claim" THEN ClaimReason(cmd)
    ELSE IF ENABLED CmdAction(cmd) THEN "applied"
    ELSE "guard-rejected"

SchedInit == PRInit /\ pc = 0 /\ verdict = "initial"
SchedNext ==
    /\ pc <= Len(Schedule)
    /\ pc' = pc + 1
    /\ IF pc < Len(Schedule)
       THEN LET cmd == Schedule[pc + 1]
                why == Reason(cmd)
            IN /\ verdict' = why
               /\ IF why = "applied" THEN CmdAction(cmd) ELSE UNCHANGED prVars
       ELSE /\ verdict' = "finished" /\ UNCHANGED prVars

SchedType == /\ pc \in 0..(Len(Schedule) + 1)
             /\ verdict \in {"initial", "applied", "offline", "job-not-ready",
                            "attempt-limit", "global-capacity", "worker-capacity",
                            "guard-rejected", "finished"}
GuardAgrees == IF pc < Len(Schedule)
               THEN (Reason(Schedule[pc + 1]) = "applied") <=> ENABLED CmdAction(Schedule[pc + 1])
               ELSE TRUE

\* The deliberate terminal witness proves every requested command was reached.
\* All preceding native state invariants and guard agreement must hold.
NoFinished == pc <= Len(Schedule)
====================================================================================
