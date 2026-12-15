#!/bin/sh
# Creates the pipeline's topics in Redpanda, or brings their settings up to date when
# they already exist (ADR 0023). Safe to run again: Compose runs it on every `task up`.
# It runs inside the Redpanda image, which has rpk and sh but no Python. rpk finds the
# broker through RPK_BROKERS and RPK_ADMIN_HOSTS (default: localhost).
set -eu

MINUTE=60000 # milliseconds
HOUR=$((60 * MINUTE))
DAY=$((24 * HOUR))
MIB=1048576 # bytes

# Topics are made here only. A program that names a missing topic gets an error,
# instead of a new, empty topic that nothing reads (Redpanda's dev mode creates them).
rpk cluster config set auto_create_topics_enabled false >/dev/null
echo "automatic topic creation is off"

# topic NAME PARTITIONS KEEP_MS KEEP_BYTES SEGMENT_MS
#   KEEP_MS, KEEP_BYTES  messages are deleted after this long, or once a partition holds
#                        this much (whichever comes first). KEEP_BYTES is per partition.
#   SEGMENT_MS           Redpanda deletes whole files (segments) only, and a quiet topic's
#                        file stays open for 2 weeks by default, its old messages with it.
#                        Closing a file this often lets deletion keep up. 10 min is the least.
topic() {
  name=$1 partitions=$2 keep_ms=$3 keep_bytes=$4 segment_ms=$5
  if output=$(rpk topic create "$name" --partitions "$partitions" --replicas 1 \
    -c cleanup.policy=delete -c retention.ms="$keep_ms" \
    -c retention.bytes="$keep_bytes" -c segment.ms="$segment_ms" 2>&1); then
    echo "created $name"
  elif echo "$output" | grep -q TOPIC_ALREADY_EXISTS; then
    # The partition count is left as it is: adding partitions moves keys to other
    # partitions, so it is a decision for a person, not this script.
    if ! output=$(rpk topic alter-config "$name" --set cleanup.policy=delete \
      --set retention.ms="$keep_ms" --set retention.bytes="$keep_bytes" \
      --set segment.ms="$segment_ms" 2>&1); then
      echo "$output" >&2
      exit 1
    fi
    echo "updated $name"
  else
    echo "$output" >&2
    exit 1
  fi
}

# Log lines from the OpenTelemetry Collector (task 4.2), and the same lines parsed by
# log-ingestor (4.3). A day of them, so a fixed ingestor can read the day again.
topic logs.raw 3 "$DAY" $((1024 * MIB)) "$HOUR"
topic logs.parsed 3 "$DAY" $((512 * MIB)) "$HOUR"
# What the detector flags (Phase 5): little data, kept a week.
topic anomalies 1 $((7 * DAY)) $((64 * MIB)) "$DAY"
# Updates for the dashboard's live view: only the latest matter.
topic events.live 1 "$HOUR" $((64 * MIB)) $((10 * MINUTE))

rpk topic list
