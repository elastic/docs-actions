#!/usr/bin/env bash
set -euo pipefail
path="$(cat "$1")"
curl -sS -o /dev/null "${CAPTURE_URL}${path}"
