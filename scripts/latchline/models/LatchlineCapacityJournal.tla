---------------------- MODULE LatchlineCapacityJournal ----------------------
EXTENDS LatchlineCapacitySchedule

CONSTANTS EarlyPublish, LosePrefixOnAbort
VARIABLES durable, active, target, publishedBoundary, abortedAfterCommit

journalVars == <<jobs, lastJob, online, interruptedPair, pc, verdict,
                 durable, active, target, publishedBoundary, abortedAfterCommit>>

\* Fixed, labeled control schedule. The parameterized schedule interpreter
\* is separately verified for arbitrary valid command lists up to 128.
JournalSchedule ==
    <<[op |-> "claim", job |-> "ingest", worker |-> "worker-a", token |-> 0],
      [op |-> "claim", job |-> "index", worker |-> "worker-a", token |-> 0],
      [op |-> "claim", job |-> "index", worker |-> "worker-b", token |-> 0],
      [op |-> "crash", job |-> "no-job", worker |-> "no-worker", token |-> 0],
      [op |-> "recover", job |-> "no-job", worker |-> "no-worker", token |-> 0],
      [op |-> "expire", job |-> "ingest", worker |-> "no-worker", token |-> 0],
      [op |-> "claim", job |-> "report", worker |-> "worker-a", token |-> 0],
      [op |-> "commit", job |-> "report", worker |-> "worker-a", token |-> 1],
      [op |-> "ack", job |-> "report", worker |-> "worker-a", token |-> 1]>>

JournalSnapshot ==
    [jobs |-> jobs, lastJob |-> lastJob, online |-> online,
     interruptedPair |-> interruptedPair, pc |-> pc, verdict |-> verdict]

JournalInit ==
    /\ SchedInit
    /\ durable = JournalSnapshot
    /\ active = FALSE /\ target = 0 /\ publishedBoundary = 0
    /\ abortedAfterCommit = FALSE

BeginBatch ==
    /\ ~active /\ pc < Len(Schedule)
    /\ active' = TRUE
    /\ target' \in (pc + 1)..Len(Schedule)
    /\ UNCHANGED <<SchedVars, durable, publishedBoundary, abortedAfterCommit>>

AdvanceBatch ==
    /\ active /\ pc < target
    /\ SchedNext
    /\ UNCHANGED <<durable, active, target, publishedBoundary, abortedAfterCommit>>

PublishBatch ==
    /\ active /\ (pc = target \/ EarlyPublish)
    /\ durable' = JournalSnapshot
    /\ publishedBoundary' = target
    /\ active' = FALSE /\ target' = pc
    /\ UNCHANGED <<SchedVars, abortedAfterCommit>>

RestorePrefix ==
    /\ jobs' = durable.jobs /\ lastJob' = durable.lastJob
    /\ online' = durable.online /\ interruptedPair' = durable.interruptedPair
    /\ pc' = durable.pc /\ verdict' = durable.verdict

LosePrefix ==
    /\ jobs' = [j \in Jobs |-> InitialJob] /\ lastJob' = NoJob
    /\ online' = TRUE /\ interruptedPair' = FALSE
    /\ pc' = 0 /\ verdict' = "initial"

AbortBatch ==
    /\ active
    /\ IF LosePrefixOnAbort /\ durable.pc > 0 THEN LosePrefix ELSE RestorePrefix
    /\ active' = FALSE /\ target' = durable.pc
    /\ abortedAfterCommit' = (abortedAfterCommit \/ (durable.pc > 0 /\ pc > durable.pc))
    /\ UNCHANGED <<durable, publishedBoundary>>

JournalNext == BeginBatch \/ AdvanceBatch \/ PublishBatch \/ AbortBatch
JournalSpec == JournalInit /\ [][JournalNext]_journalVars

JournalShape ==
    /\ durable.pc \in 0..Len(Schedule)
    /\ pc \in 0..Len(Schedule)
    /\ target \in 0..Len(Schedule)
    /\ active \in BOOLEAN /\ abortedAfterCommit \in BOOLEAN
    /\ publishedBoundary = durable.pc
    /\ IF active
          THEN /\ durable.pc <= pc /\ pc <= target /\ durable.pc < target
          ELSE /\ pc = target /\ JournalSnapshot = durable

\* A draft can advance through accepted/rejected commands, but only its
\* completed boundary becomes durable. Abort restores the intact prefix.
PrivateDraft == [][active /\ active' => UNCHANGED durable]_journalVars
MonotoneCommitted == [][durable'.pc >= durable.pc]_journalVars
NoCommittedBatch == durable.pc = 0
NoAbortAfterCommitted == ~abortedAfterCommit
=============================================================================
