#!/usr/bin/env bash
# Fetch new Garmin data and rebuild the files the app reads.
set -euo pipefail
cd "$(dirname "$0")"
[ -d .venv ] && source .venv/bin/activate
python -m garminlab sync
