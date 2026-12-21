#!/bin/sh
# Fail on an unexpected model result, including a false-negative control.
set -eu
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
    python3 scripts/replay.py "$1" "$tmp/$1.json"
}
negative Unfenced PublicationIsCurrent
negative OwnerOnly PublicationIsCurrent
negative LooseReplay AckMatchesPublication
grep -F '<AckRetry' "$tmp/LooseReplay.log"
negative ReplayWitness NoRetryAcknowledged
grep -F '<AckRetry' "$tmp/ReplayWitness.log"
negative MissingExhaustion AttemptBudgetAccounted
negative ExhaustionWitness NoExhaustionReached
python3 scripts/test_replay.py "$tmp"
