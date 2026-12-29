#!/bin/bash
set -e

source /usr/local/bin/adr-runtime-user.sh
adr_configure_runtime_user
adr_prepare_writable_directory /app/data
adr_prepare_writable_directory /app/data/run
adr_prepare_writable_directory /app/data/arxiv
exec gosu "$ADR_APP_USER" env PYTHONPATH=/app/src python -m utils.arxiv_collector "$@"
