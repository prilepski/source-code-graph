#!/bin/sh
# Nightly full rebuild of the code graph (Linux and macOS; see docs/scheduled-rebuilds.md).
#
#   nightly-rebuild.sh CONFIG [COMMAND [ARGUMENT...]]
#
# 1. refuses to run twice at the same time on the same machine (two builds into one output directory would trample each other's work/);
# 2. rebuilds into output.dir: the previous database keeps being served until the new one is complete and verified, and a failed
#    build leaves it untouched (the script then exits with the build's exit code, 1, so cron mails or your scheduler alerts);
# 3. compares the database content hash before and after: when it is the same, nothing downstream needs to run.
#    Otherwise COMMAND is run (publish the database, copy it to a share, ping a channel, ...).
#
# Environment:  LEGACY_GRAPH  the command to run (default: legacy-graph); in cron use the absolute path, for example /opt/graph/.venv/bin/legacy-graph
#               LOCKDIR       the lock directory (default: ${TMPDIR:-/tmp}/legacy-graph-nightly.lock)
set -eu

LG=${LEGACY_GRAPH:-legacy-graph}
LOCK=${LOCKDIR:-${TMPDIR:-/tmp}/legacy-graph-nightly.lock}
CONFIG=${1:?usage: nightly-rebuild.sh CONFIG [COMMAND [ARGUMENT...]]}
shift

if ! mkdir "$LOCK" 2>/dev/null; then
    echo "another nightly rebuild is running (lock $LOCK): nothing done" >&2
    exit 0
fi
trap 'rmdir "$LOCK"' EXIT HUP INT TERM

# "status" exits 2 when there is no complete build yet (the first night): the hash is then empty.
hash_of() {
    $LG status --config "$CONFIG" 2>/dev/null | sed -n 's/^content_hash: //p'
}

before=$(hash_of || true)
$LG build --config "$CONFIG"
after=$(hash_of)

if [ -n "$before" ] && [ "$before" = "$after" ]; then
    echo "the graph did not change ($after): skipping downstream work"
    exit 0
fi
echo "the graph changed: ${before:-none} -> $after"
if [ "$#" -gt 0 ]; then
    "$@"
fi
