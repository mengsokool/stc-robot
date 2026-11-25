#!/usr/bin/env bash
# Builds ui/dist with the pinned pnpm (via npx, so no global install is needed).
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT}/ui"
export CI=1   # non-interactive pnpm
npx --yes pnpm@10.19.0 install --frozen-lockfile
npx --yes pnpm@10.19.0 build
