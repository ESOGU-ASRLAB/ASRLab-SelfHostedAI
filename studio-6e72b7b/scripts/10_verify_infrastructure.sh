#!/usr/bin/env bash
set -euo pipefail

project=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd "$project"
./scripts/07_install_docker.sh --verify
./scripts/02_install_ollama.sh --verify
./scripts/06_configure_openclaw.sh --cli config validate
./scripts/06_configure_openclaw.sh --cli gateway health --json | jq -e 'select(.ok) | {ok}'
./scripts/06_configure_openclaw.sh --cli security audit --deep --json | jq -e '
  select(.summary.critical == 0) |
  {summary, findings:[.findings[] | {checkId, severity, title}]}
'
listeners=$(ss -H -lnt '( sport = :2375 or sport = :2376 or sport = :11434 or sport = :18789 )')
printf '%s\n' "$listeners"
awk '
    $4 == "127.0.0.1:11434" { ollama++; next }
    $4 == "127.0.0.1:18789" { gateway++; next }
    $4 == "[::1]:18789" { next }
    { unexpected=1 }
    END { exit (ollama != 1 || gateway != 1 || unexpected) }
' <<< "$listeners"
available=$(df -B1 --output=avail "$project" | awk 'NR == 2 {print $1}')
printf 'Internal disk free: %s bytes\n' "$available"
(( available >= 15 * 1024**3 ))
python3 -I -B tests/test_storage_management.py
