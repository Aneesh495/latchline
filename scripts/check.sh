#!/bin/sh
# Fail on an unexpected model result, including a false-negative control.
set -eu
export PYTHONDONTWRITEBYTECODE=1
if [ "$#" -ne 1 ]; then
    echo "usage: sh scripts/check.sh PATH_TO_TLA2TOOLS" >&2
    exit 2
fi
case "$1" in
    /*) jar=$1 ;;
    *) jar=$PWD/$1 ;;
esac
if [ ! -f "$jar" ]; then
    echo "TLC jar not found: $jar" >&2
    exit 2
fi
cd "$(dirname "$0")/.."
root=$PWD
cd "$root/scripts/latchline/models"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
tlc() {
    config=$1
    shift
    java -cp "$jar" tlc2.TLC -noGenerateSpecTE -workers 1 -metadir "$tmp/$config" -config "$config.cfg" "$@" Latchline.tla
}
tlc Fenced >"$tmp/fenced.log" 2>&1 || { cat "$tmp/fenced.log" >&2; exit 1; }
grep -F 'Model checking completed. No error has been found.' "$tmp/fenced.log"
grep -F 'distinct states found' "$tmp/fenced.log"
negative() {
    if tlc "$1" -dumpTrace json "$tmp/$1.json" >"$tmp/$1.log" 2>&1; then
        echo "$1 control unexpectedly passed" >&2
        exit 1
    fi
    grep -F "Invariant $2 is violated" "$tmp/$1.log" || {
        cat "$tmp/$1.log" >&2
        exit 1
    }
    python3 "$root/scripts/replay.py" "$1" "$tmp/$1.json"
}
negative Unfenced PublicationIsCurrent
negative OwnerOnly PublicationIsCurrent
negative LooseReplay AckMatchesPublication
grep -F '<AckRetry' "$tmp/LooseReplay.log"
negative ReplayWitness NoRetryAcknowledged
grep -F '<AckRetry' "$tmp/ReplayWitness.log"
negative MissingExhaustion AttemptBudgetAccounted
negative ExhaustionWitness NoExhaustionReached
# Cancellation composes with the original actions but has a separate terminal
# action property; the older six profiles retain their original specification.
tlc_cancel() {
    cancel_config=$1
    shift
    java -cp "$jar" tlc2.TLC -noGenerateSpecTE -workers 1 \
        -metadir "$tmp/$cancel_config" -config "$cancel_config.cfg" "$@" LatchlineCancel.tla
}
tlc_cancel CancelFenced >"$tmp/cancel.log" 2>&1 || { cat "$tmp/cancel.log" >&2; exit 1; }
grep -F 'Model checking completed. No error has been found.' "$tmp/cancel.log"
grep -F 'distinct states found' "$tmp/cancel.log"
cancel_control() {
    rc=0
    tlc_cancel "$1" -dumpTrace json "$tmp/$1.json" >"$tmp/$1.log" 2>&1 || rc=$?
    if [ "$rc" -ne "$2" ] || ! grep -F "$3" "$tmp/$1.log"; then
        cat "$tmp/$1.log" >&2
        exit 1
    fi
    python3 "$root/scripts/replay.py" "$1" "$tmp/$1.json"
}
cancel_control CancelLateFinish 13 'Action property CancellationTerminal is violated.'
cancel_control CancelWitness 12 'Invariant NoCancelledReached is violated.'
python3 "$root/scripts/test_replay.py" "$tmp"

# The two-job projection checks the transition's write footprint separately.
tlc_pair() {
    pair_config=$1
    shift
    java -cp "$jar" tlc2.TLC -noGenerateSpecTE -workers 1 \
        -metadir "$tmp/$pair_config" -config "$pair_config.cfg" "$@" LatchlinePair.tla
}
tlc_pair PairIsolated >"$tmp/pair.log" 2>&1 || { cat "$tmp/pair.log" >&2; exit 1; }
grep -F 'Model checking completed. No error has been found.' "$tmp/pair.log"
grep -F 'distinct states found' "$tmp/pair.log"

pair_control() {
    rc=0
    tlc_pair "$1" -dumpTrace json "$tmp/$1.json" >"$tmp/$1.log" 2>&1 || rc=$?
    if [ "$rc" -ne "$2" ] || ! grep -F "$3" "$tmp/$1.log"; then
        cat "$tmp/$1.log" >&2
        exit 1
    fi
}
pair_control PairCrossExpiry 13 'Action property JobIsolation is violated.'
pair_control PairMixedWitness 12 'Invariant NoMixedOutcome is violated.'
python3 "$root/scripts/replay_pair.py" PairCrossExpiry "$tmp/PairCrossExpiry.json"
python3 "$root/scripts/replay_pair.py" PairMixedWitness "$tmp/PairMixedWitness.json"
# Extend the projection without changing the older pair configurations.
tlc_pair_cancel() {
    pc_config=$1
    shift
    java -cp "$jar" tlc2.TLC -noGenerateSpecTE -workers 1 \
        -metadir "$tmp/$pc_config" -config "$pc_config.cfg" "$@" LatchlinePairCancel.tla
}
tlc_pair_cancel PairCancelIsolated >"$tmp/pair-cancel.log" 2>&1 || { cat "$tmp/pair-cancel.log" >&2; exit 1; }
grep -F 'Model checking completed. No error has been found.' "$tmp/pair-cancel.log"
grep -F 'distinct states found' "$tmp/pair-cancel.log"
pair_cancel_control() {
    rc=0
    tlc_pair_cancel "$1" -dumpTrace json "$tmp/$1.json" >"$tmp/$1.log" 2>&1 || rc=$?
    if [ "$rc" -ne "$2" ] || ! grep -F "$3" "$tmp/$1.log"; then
        cat "$tmp/$1.log" >&2
        exit 1
    fi
    python3 "$root/scripts/replay_pair.py" "$1" "$tmp/$1.json"
}
pair_cancel_control PairCrossCancel 13 'Action property JobIsolation is violated.'
pair_cancel_control PairCancelWitness 12 'Invariant NoCancelledSiblingAck is violated.'
python3 "$root/scripts/test_replay_pair.py" "$tmp"

# Model process availability independently from the persistent authority.
tlc_restart() {
    restart_config=$1
    shift
    java -cp "$jar" tlc2.TLC -noGenerateSpecTE -workers 1 \
        -metadir "$tmp/$restart_config" -config "$restart_config.cfg" "$@" LatchlineRestart.tla
}
tlc_restart RestartDurable >"$tmp/restart.log" 2>&1 || { cat "$tmp/restart.log" >&2; exit 1; }
grep -F 'Model checking completed. No error has been found.' "$tmp/restart.log"
grep -F 'distinct states found' "$tmp/restart.log"
restart_control() {
    rc=0
    tlc_restart "$1" -dumpTrace json "$tmp/$1.json" >"$tmp/$1.log" 2>&1 || rc=$?
    if [ "$rc" -ne "$2" ] || ! grep -F "$3" "$tmp/$1.log"; then
        cat "$tmp/$1.log" >&2
        exit 1
    fi
    python3 "$root/scripts/replay_restart.py" "$1" "$tmp/$1.json"
}
restart_control RestartLostPublication 13 'Action property RestartPreservesAuthority is violated.'
restart_control RestartWitness 12 'Invariant NoRecoveredAcknowledgment is violated.'
python3 "$root/scripts/test_replay_restart.py" "$tmp"

# Separate the atomic effect from volatile completion-response delivery.
tlc_delivery() {
    delivery_config=$1
    shift
    java -cp "$jar" tlc2.TLC -noGenerateSpecTE -workers 1 \
        -metadir "$tmp/$delivery_config" -config "$delivery_config.cfg" "$@" LatchlineDelivery.tla
}
tlc_delivery DeliveryOnce >"$tmp/delivery.log" 2>&1 || { cat "$tmp/delivery.log" >&2; exit 1; }
grep -F 'Model checking completed. No error has been found.' "$tmp/delivery.log"
grep -F 'distinct states found' "$tmp/delivery.log"
delivery_control() {
    rc=0
    tlc_delivery "$1" -dumpTrace json "$tmp/$1.json" >"$tmp/$1.log" 2>&1 || rc=$?
    if [ "$rc" -ne 12 ] || ! grep -F "$2" "$tmp/$1.log"; then
        cat "$tmp/$1.log" >&2
        exit 1
    fi
    python3 "$root/scripts/replay_delivery.py" "$1" "$tmp/$1.json"
}
delivery_control DeliveryDuplicate 'Invariant EffectExactlyOnce is violated.'
delivery_control DeliveryWitness 'Invariant NoRecoveredDelivery is violated.'
python3 "$root/scripts/test_replay_delivery.py" "$tmp"

# Compose durable cancellation with restart and volatile response delivery.
tlc_cancel_delivery() {
    cd_config=$1
    shift
    java -cp "$jar" tlc2.TLC -noGenerateSpecTE -workers 1 \
        -metadir "$tmp/$cd_config" -config "$cd_config.cfg" "$@" LatchlineCancelDelivery.tla
}
tlc_cancel_delivery CancelDeliveryDurable >"$tmp/cancel-delivery.log" 2>&1 || {
    cat "$tmp/cancel-delivery.log" >&2; exit 1
}
grep -F 'Model checking completed. No error has been found.' "$tmp/cancel-delivery.log"
grep -F 'distinct states found' "$tmp/cancel-delivery.log"
cancel_delivery_control() {
    rc=0
    tlc_cancel_delivery "$1" -dumpTrace json "$tmp/$1.json" >"$tmp/$1.log" 2>&1 || rc=$?
    if [ "$rc" -ne "$2" ] || ! grep -F "$3" "$tmp/$1.log"; then
        cat "$tmp/$1.log" >&2
        exit 1
    fi
    python3 "$root/scripts/replay_cancel_delivery.py" "$1" "$tmp/$1.json"
}
cancel_delivery_control CancelDeliveryLost 13 'Action property CDCancellationTerminal is violated.'
cancel_delivery_control CancelDeliveryWitness 12 'Invariant NoRecoveredCancellation is violated.'
python3 "$root/scripts/test_replay_cancel_delivery.py" "$tmp"

# Combine the independent per-job authority records with process availability.
tlc_pair_restart() {
    pr_config=$1
    shift
    java -cp "$jar" tlc2.TLC -noGenerateSpecTE -workers 1 \
        -metadir "$tmp/$pr_config" -config "$pr_config.cfg" "$@" LatchlinePairRestart.tla
}
tlc_pair_restart PairRestartDurable -dump "$tmp/reachable" >"$tmp/pair-restart.log" 2>&1 || {
    cat "$tmp/pair-restart.log" >&2; exit 1
}
grep -F 'Model checking completed. No error has been found.' "$tmp/pair-restart.log"
grep -F 'distinct states found' "$tmp/pair-restart.log"
pair_restart_control() {
    rc=0
    tlc_pair_restart "$1" -dumpTrace json "$tmp/$1.json" >"$tmp/$1.log" 2>&1 || rc=$?
    if [ "$rc" -ne "$2" ] || ! grep -F "$3" "$tmp/$1.log"; then
        cat "$tmp/$1.log" >&2
        exit 1
    fi
    python3 "$root/scripts/replay_pair_restart.py" "$1" "$tmp/$1.json"
}
pair_restart_control PairRestartReset 13 'Action property PRDurableAuthority is violated.'
pair_restart_control PairRestartWitness 12 'Invariant NoRecoveredPair is violated.'
python3 "$root/scripts/test_replay_pair_restart.py" "$tmp"


# Capacity admission composes with durable multi-job restart semantics.
tlc_capacity() {
    cap_config=$1
    shift
    java -cp "$jar" tlc2.TLC -noGenerateSpecTE -workers 1 \
        -metadir "$tmp/$cap_config" -config "$cap_config.cfg" "$@" LatchlineCapacity.tla
}
tlc_capacity CapacityBounded -dump "$tmp/capacity" >"$tmp/capacity.log" 2>&1 || {
    cat "$tmp/capacity.log" >&2; exit 1
}
grep -F 'Model checking completed. No error has been found.' "$tmp/capacity.log"
grep -F 'distinct states found' "$tmp/capacity.log"
capacity_control() {
    rc=0
    tlc_capacity "$1" -dumpTrace json "$tmp/$1.json" >"$tmp/$1.log" 2>&1 || rc=$?
    if [ "$rc" -ne 12 ] || ! grep -F "Invariant $2 is violated." "$tmp/$1.log"; then
        cat "$tmp/$1.log" >&2; exit 1
    fi
}
capacity_control CapacityGlobalMissing GlobalCapacity
capacity_control CapacityWorkerMissing WorkerCapacity
capacity_control CapacitySaturation NoSaturation
python3 "$root/scripts/test_capacity_model.py" "$tmp"
python3 "$root/scripts/test_capacity_schedule.py" "$jar"
python3 "$root/scripts/test_capacity_journal.py" "$jar"
python3 "$root/scripts/test_capacity_batch.py" "$jar"

# Model publication/rollback boundaries separately from the SQLite runtime.
tlc_journal() {
    journal_config=$1
    shift
    java -cp "$jar" tlc2.TLC -noGenerateSpecTE -workers 1 \
        -metadir "$tmp/$journal_config" -config "$journal_config.cfg" "$@" LatchlineCapacityJournal.tla
}
tlc_journal CapacityJournal -dump "$tmp/capacity-journal" >"$tmp/capacity-journal.log" 2>&1 || {
    cat "$tmp/capacity-journal.log" >&2; exit 1
}
grep -F 'Model checking completed. No error has been found.' "$tmp/capacity-journal.log"
grep -F 'distinct states found' "$tmp/capacity-journal.log"
journal_control() {
    rc=0
    tlc_journal "$1" -dumpTrace json "$tmp/$1.json" >"$tmp/$1.log" 2>&1 || rc=$?
    if [ "$rc" -ne 12 ] || ! grep -F "Invariant $2 is violated." "$tmp/$1.log"; then
        cat "$tmp/$1.log" >&2; exit 1
    fi
}
journal_control CapacityJournalEarly JournalShape
journal_control CapacityJournalLostPrefix JournalShape
journal_control CapacityJournalCommitWitness NoCommittedBatch
journal_control CapacityJournalAbortWitness NoAbortAfterCommitted
python3 "$root/scripts/test_capacity_protocol.py" "$tmp"

# Exercise the end-user scenario CLI against the actual TLC witness states.
python3 "$root/scripts/test_scenario.py" "$tmp"
python3 "$root/scripts/test_scenario_contract.py"
python3 "$root/scripts/scenario.py" run "$root/examples/recovered-pair.json" >"$tmp/scenario.json"
python3 "$root/scripts/scenario.py" verify "$root/examples/recovered-pair.json" "$tmp/scenario.json"
python3 "$root/scripts/scenario_tlc.py" "$jar" "$root/examples/recovered-pair.json" "$tmp/scenario.json"
python3 "$root/scripts/test_scenario_tlc.py" "$jar"

# Check the actual shipped gallery through replay, SQL persistence, and
# independent TLC guards, not merely the example JSON syntax.
python3 "$root/scripts/test_scenario_gallery.py"
for name in same-worker-retry exhausted-pair; do
    python3 "$root/scripts/scenario.py" example "$name" >"$tmp/$name.json"
    python3 "$root/scripts/scenario.py" run "$tmp/$name.json" >"$tmp/$name-receipt.json"
    python3 "$root/scripts/sqlite_store.py" "$tmp/$name.json" "$tmp/$name.db" >"$tmp/$name-persisted.json"
    cmp "$tmp/$name-receipt.json" "$tmp/$name-persisted.json"
    python3 "$root/scripts/scenario.py" inspect "$tmp/$name.json" "$tmp/$name-receipt.json"
    python3 "$root/scripts/scenario_tlc.py" "$jar" "$tmp/$name.json" "$tmp/$name-receipt.json"
done

# Replay the same schedule through actual transactions and reopen the database.
python3 "$root/scripts/test_sqlite_store.py"
python3 "$root/scripts/test_sqlite_contention.py"
python3 "$root/scripts/test_history.py"
python3 "$root/scripts/test_history_explanation.py"
python3 "$root/scripts/test_history_diagnosis.py"
python3 "$root/scripts/test_history_compare.py"
python3 "$root/scripts/test_history_cohort.py"
python3 "$root/scripts/test_capture.py"
python3 "$root/scripts/test_capture_gallery.py"
python3 "$root/scripts/test_capture_attempts.py"
python3 "$root/scripts/test_plan_history.py"
python3 "$root/scripts/test_history_tlc.py" "$jar"
python3 "$root/scripts/test_authority_cli.py"
python3 "$root/scripts/test_guard_catalogue.py"
python3 "$root/scripts/sqlite_store.py" "$root/examples/recovered-pair.json" "$tmp/authority.db" >"$tmp/persisted.json"
cmp "$tmp/scenario.json" "$tmp/persisted.json"
python3 "$root/scripts/scenario_tlc.py" "$jar" "$root/examples/recovered-pair.json" "$tmp/persisted.json"

# Exercise every reachable durable record with every valid service command.
python3 "$root/scripts/test_edge_tlc.py" "$jar"
python3 "$root/scripts/test_reachable_dump.py"
LATCHLINE_TLC_DUMP="$tmp/reachable.dump" LATCHLINE_TLC_JAR="$jar" python3 "$root/scripts/test_sqlite_coverage.py"

# Reject release-input mistakes before downloads or output changes.
python3 "$root/scripts/test_release.py"
