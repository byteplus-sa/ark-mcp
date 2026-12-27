#!/usr/bin/env bash
# Phase 0 probe for plans/PLAN_MODELARK_ASSET_LIBRARY.md.
# Usage: scripts/asset_library_probe.sh <public-https-image-url | -> [group-name]
# Use "-" for a private URL on stdin. Use only fictional synthetic characters.
# Creates an AIGC group and image, prints their IDs and never deletes them.
set +x
set -euo pipefail
url="${1:?usage: $0 <public-https-image-url | -> [group-name]}"
if [[ "$url" == "-" ]]; then
  IFS= read -r url || [[ -n "$url" ]]
fi
dir="${BASH_SOURCE[0]%/*}"
[[ "$dir" != "${BASH_SOURCE[0]}" ]] || dir=.
printf '%s\0%s' "$url" "${2:-mcp-api-test}" | python3 -I -S -B "$dir/ark_openapi_sign.py" --asset-probe
