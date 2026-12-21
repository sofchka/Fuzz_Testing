#!/usr/bin/env bash
# Run both fulfillment fixtures with identical generated inputs.
set -euo pipefail
cd "$(dirname "$0")"
seed=${1:-42}
samples=${2:-12}
if (( $# > 2 )) || ! [[ $seed =~ ^[0-9]+$ && $samples =~ ^[0-9]+$ ]]; then
  echo "Usage: bash fuzz-test.sh [seed] [samples]" >&2
  exit 2
fi
report_dir=ProjectS5-main/reports/fuzz
compose=(docker compose -p "${COMPOSE_PROJECT_NAME:-project30}" -f ProjectS5-main/compose.yaml)
mkdir -p "$report_dir" || exit 2
"${compose[@]}" build schema-check || exit 2

for mode in clean buggy; do
  name="$mode-seed-$seed-samples-$samples.json"
  status=0
  "${compose[@]}" run --rm -T --no-deps -v "$PWD/$report_dir:/reports" \
    --entrypoint schema-check schema-check \
    --fixture "$mode" --seed "$seed" --samples "$samples" \
    --report "/reports/$name" || status=$?
  printf '%s fixture | exit %s | %s/%s\n' "$mode" "$status" "$report_dir" "$name"
  case "$mode:$status" in
    clean:0|buggy:1) ;;
    *) exit 2 ;;
  esac
done
