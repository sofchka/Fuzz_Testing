#!/usr/bin/env bash
# This checkout keeps the current Fieldwork application under ProjectS5-main.
set -eu
cd "$(dirname "$0")/../ProjectS5-main"
export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-project30}"
exec bash scripts/project30.sh "$@"
