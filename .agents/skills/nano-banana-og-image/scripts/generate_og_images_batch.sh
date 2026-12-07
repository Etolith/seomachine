#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(pwd -P)"
GEN_SCRIPT="${SCRIPT_DIR}/generate_og_image.sh"
DEFAULT_MANIFEST="${SCRIPT_DIR}/../references/high-intent-pages.tsv"

MANIFEST_PATH=""
ONLY_REGEX=""
DRY_RUN=0
SEED_OFFSET=""

usage() {
  cat <<'__USAGE__'
Usage:
  bash .agents/skills/nano-banana-og-image/scripts/generate_og_images_batch.sh [options]

Options:
  --manifest <path>      Required workspace TSV manifest path
  --only <regex>         Filter rows by output path regex
  --seed-offset <int>    Deterministic seed base; each row uses base + row_index
  --dry-run              Print commands without executing
  --help                 Show this message
__USAGE__
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --manifest)
      MANIFEST_PATH="$2"
      shift 2
      ;;
    --only)
      ONLY_REGEX="$2"
      shift 2
      ;;
    --seed-offset)
      SEED_OFFSET="$2"
      shift 2
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      usage
      exit 1
      ;;
  esac
done

if [[ -z "$MANIFEST_PATH" ]]; then
  echo "--manifest is required; copy references/high-intent-pages.tsv into your workspace." >&2
  exit 1
fi

if [[ "$MANIFEST_PATH" != /* ]]; then
  MANIFEST_PATH="${REPO_ROOT}/${MANIFEST_PATH}"
fi

if [[ ! -f "$MANIFEST_PATH" ]]; then
  echo "Manifest not found: $MANIFEST_PATH" >&2
  exit 1
fi

if [[ -n "$SEED_OFFSET" && ! "$SEED_OFFSET" =~ ^-?[0-9]+$ ]]; then
  echo "--seed-offset must be an integer." >&2
  exit 1
fi

row_index=0
total=0
generated=0

while IFS=$'\t' read -r output_path title headline subtitle subject badge; do
  if [[ -z "${output_path}" || "${output_path}" == \#* ]]; then
    continue
  fi

  total=$((total + 1))

  if [[ -n "$ONLY_REGEX" ]] && ! [[ "$output_path" =~ $ONLY_REGEX ]]; then
    continue
  fi

  cmd=(
    bash "$GEN_SCRIPT"
    --output "$output_path"
    --title "$title"
    --headline "$headline"
    --subtitle "$subtitle"
    --subject "$subject"
    --badge "${badge:-}"
  )

  if [[ -n "$SEED_OFFSET" ]]; then
    cmd+=(--seed "$((SEED_OFFSET + row_index))")
  fi

  row_index=$((row_index + 1))
  generated=$((generated + 1))

  echo "[$generated] Generating ${output_path}"

  if [[ "$DRY_RUN" -eq 1 ]]; then
    printf '  %q ' "${cmd[@]}"
    printf '\n'
  else
    "${cmd[@]}"
  fi
done < "$MANIFEST_PATH"

echo "Processed ${generated} rows (manifest rows counted: ${total})."
