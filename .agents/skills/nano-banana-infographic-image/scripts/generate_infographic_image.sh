#!/usr/bin/env bash
set -euo pipefail

MODEL_ID="fal-ai/nano-banana-2"
QUEUE_URL="https://queue.fal.run/${MODEL_ID}"
POLL_INTERVAL=2
TIMEOUT_SECONDS=300

TITLE=""
HEADLINE=""
SUBTITLE=""
SUBJECT=""
STRUCTURE=""
FORMAT="infographic"
SLUG=""
OUTPUT_PATH=""
PROMPT=""
STYLE_GUIDE="${SEO_IMAGE_STYLE_GUIDE:-context/style-guide.md}"
STYLE_CONTEXT=""
DRY_RUN=0
NEGATIVE_PROMPT="black and white, monochrome, grayscale, sepia, desaturated, dark moody lighting, cluttered composition, low contrast, cartoon, comic, mascot, childish illustration, messy labels, gibberish letters, typo, misspelled text, watermark, stock-photo collage, busy background, extra limbs, distorted mouth anatomy"
SEED=""
ASPECT_RATIO="3:4"
RESIZE_GEOMETRY="1536x2048"
NO_RESIZE=0
NO_LOGO=1
LOGO_GRAVITY="southeast"
LOGO_GEOMETRY="+36+36"
LOGO_WIDTH=110
LOGO_OPACITY="0.18"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(pwd -P)"
LOGO_PATH=""

usage() {
  cat <<'__USAGE__'
Usage:
  bash .agents/skills/nano-banana-infographic-image/scripts/generate_infographic_image.sh \
    --slug "process-map" \
    --title "Process overview" \
    --headline "PROCESS OVERVIEW" \
    --subtitle "Key stages at a glance" \
    --subject "editorial educational infographic" \
    --structure "3-column process diagram with short labels"

Required:
  --title, --headline, --subtitle, --subject

Optional:
  --slug <slug>               Save to output/images/<slug>.jpg
  --output <path>             Absolute or repo-relative output file
  --structure <text>          Explicit layout notes for the diagram
  --format <type>             Prompt shape: infographic (default) or pronunciation-card
  --prompt <text>             Full prompt override
  --negative-prompt <text>    Override default negative prompt
  --seed <int>                Optional deterministic seed
  --aspect-ratio <ratio>      fal aspect ratio (default: 3:4)
  --resize <geometry>         Final resize geometry (default: 1536x2048)
  --logo-path <path>          Optional logo override
  --logo-gravity <gravity>    ImageMagick gravity (default: southeast)
  --logo-geometry <offset>    ImageMagick geometry offset (default: +36+36)
  --logo-width <pixels>       Resize logo width in px (default: 110)
  --logo-opacity <0..1>       Overlay logo alpha multiplier (default: 0.18)
  --no-logo                   Skip logo overlay step
  --no-resize                 Skip final resize
  --dry-run                 Show prompt/output without network calls
  --style-guide <path>      Brand context (default: context/style-guide.md)
  --help                      Show this message
__USAGE__
}

require_cmd() {
  local cmd="$1"
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "Missing dependency: ${cmd}" >&2
    exit 1
  fi
}

read_env_value() {
  local env_file="$1"
  local key="$2"
  local value
  value=$(awk -F= -v target="$key" 'index($0, target "=") == 1 { print substr($0, length(target) + 2); exit }' "$env_file" || true)
  value="${value%$'\r'}"
  value="${value#\"}"
  value="${value%\"}"
  value="${value#\'}"
  value="${value%\'}"
  printf "%s" "$value"
}

slugify() {
  local input="$1"
  local slug
  slug=$(printf "%s" "$input" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9]+/-/g; s/^-+//; s/-+$//')
  printf "%s" "$slug"
}

build_prompt() {
  cat <<__PROMPT__
Create a polished infographic for "${TITLE}". Subject: ${SUBJECT}. Use a clear visual hierarchy, generous whitespace, neutral editorial styling and legible contrast. ${STRUCTURE:+Structure: ${STRUCTURE}. }
Headline: "${HEADLINE}". Subtitle: "${SUBTITLE}". Keep labels short and readable; do not invent facts, logos or watermarks. ${FORMAT:+Teaching format: ${FORMAT}. }
${STYLE_CONTEXT}
__PROMPT__
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      DRY_RUN=1; shift ;;
    --style-guide)
      STYLE_GUIDE="$2"; shift 2 ;;
    --title)
      TITLE="$2"
      shift 2
      ;;
    --headline)
      HEADLINE="$2"
      shift 2
      ;;
    --subtitle)
      SUBTITLE="$2"
      shift 2
      ;;
    --subject)
      SUBJECT="$2"
      shift 2
      ;;
    --structure)
      STRUCTURE="$2"
      shift 2
      ;;
    --format)
      FORMAT="$2"
      shift 2
      ;;
    --slug)
      SLUG="$2"
      shift 2
      ;;
    --output)
      OUTPUT_PATH="$2"
      shift 2
      ;;
    --prompt)
      PROMPT="$2"
      shift 2
      ;;
    --negative-prompt)
      NEGATIVE_PROMPT="$2"
      shift 2
      ;;
    --seed)
      SEED="$2"
      shift 2
      ;;
    --aspect-ratio)
      ASPECT_RATIO="$2"
      shift 2
      ;;
    --resize)
      RESIZE_GEOMETRY="$2"
      shift 2
      ;;
    --logo-path)
      LOGO_PATH="$2"
      NO_LOGO=0
      shift 2
      ;;
    --logo-gravity)
      LOGO_GRAVITY="$2"
      shift 2
      ;;
    --logo-geometry)
      LOGO_GEOMETRY="$2"
      shift 2
      ;;
    --logo-width)
      LOGO_WIDTH="$2"
      shift 2
      ;;
    --logo-opacity)
      LOGO_OPACITY="$2"
      shift 2
      ;;
    --no-logo)
      NO_LOGO=1
      shift
      ;;
    --no-resize)
      NO_RESIZE=1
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

if [[ -z "$TITLE" || -z "$HEADLINE" || -z "$SUBTITLE" || -z "$SUBJECT" ]]; then
  echo "Missing required args: --title --headline --subtitle --subject" >&2
  usage
  exit 1
fi

if [[ "$FORMAT" != "infographic" && "$FORMAT" != "pronunciation-card" ]]; then
  echo "--format must be 'infographic' or 'pronunciation-card'." >&2
  exit 1
fi

if [[ -f "$STYLE_GUIDE" ]]; then
  STYLE_CONTEXT="Brand context (do not render these instructions as text): $(cat "$STYLE_GUIDE")"
fi

if [[ -z "$PROMPT" ]]; then
  PROMPT="$(build_prompt)"
fi

if [[ -z "$OUTPUT_PATH" ]]; then
  if [[ -z "$SLUG" ]]; then
    SLUG="$(slugify "$TITLE")"
  fi
  OUTPUT_PATH="${SEO_IMAGE_OUTPUT_DIR:-output/images}/${SLUG}.jpg"
fi
if [[ "$OUTPUT_PATH" != /* ]]; then
  OUTPUT_PATH="${REPO_ROOT}/${OUTPUT_PATH}"
fi

if [[ "$DRY_RUN" -eq 1 ]]; then
  printf 'Output: %s\nPrompt:\n%s\n' "$OUTPUT_PATH" "$PROMPT"
  exit 0
fi
if [[ -e "$OUTPUT_PATH" ]]; then
  echo "Refusing to overwrite: $OUTPUT_PATH" >&2
  exit 1
fi

mkdir -p "$(dirname "$OUTPUT_PATH")"

require_cmd curl
require_cmd jq
if [[ "$NO_LOGO" -eq 0 && ! -f "$LOGO_PATH" ]]; then
  echo "Logo file not found: $LOGO_PATH" >&2; exit 1
fi
if [[ "$NO_RESIZE" -eq 0 ]]; then require_cmd magick; fi
if [[ "$NO_RESIZE" -eq 0 || "$NO_LOGO" -eq 0 ]]; then
  require_cmd magick
fi

if [[ -z "${FAL_API_KEY:-}" ]] && [[ -f "${REPO_ROOT}/.env" ]]; then
  FAL_API_KEY="$(read_env_value "${REPO_ROOT}/.env" "FAL_API_KEY")"
fi

if [[ -z "${FAL_API_KEY:-}" ]]; then
  echo "FAL_API_KEY is required (env var or ${REPO_ROOT}/.env)." >&2
  exit 1
fi

if [[ -n "$SEED" && ! "$SEED" =~ ^-?[0-9]+$ ]]; then
  echo "--seed must be an integer." >&2
  exit 1
fi

payload=$(jq -n \
  --arg prompt "$PROMPT" \
  --arg negative_prompt "$NEGATIVE_PROMPT" \
  --arg seed "$SEED" \
  --arg aspect_ratio "$ASPECT_RATIO" \
  '{
    prompt: $prompt,
    negative_prompt: $negative_prompt,
    num_images: 1,
    aspect_ratio: $aspect_ratio,
    output_format: "jpeg",
    resolution: "4K",
    limit_generations: true,
    enable_web_search: false
  } + (if $seed != "" then { seed: ($seed | tonumber) } else {} end)')

echo "Submitting request to ${MODEL_ID}..."
submit_response=$(curl --fail --max-time 60 -sS -X POST "$QUEUE_URL" \
  -H "Authorization: Key ${FAL_API_KEY}" \
  -H "Content-Type: application/json" \
  -d "$payload")

status_url=$(printf "%s" "$submit_response" | jq -r '.status_url // empty')
response_url=$(printf "%s" "$submit_response" | jq -r '.response_url // empty')

if [[ -z "$status_url" || -z "$response_url" ]]; then
  echo "Failed to create fal request. Response:" >&2
  echo "$submit_response" >&2
  exit 1
fi

start_ts=$(date +%s)

while true; do
  status_response=$(curl --fail --max-time 60 -sS "$status_url" -H "Authorization: Key ${FAL_API_KEY}")
  status=$(printf "%s" "$status_response" | jq -r '.status // empty')

  if [[ "$status" == "COMPLETED" ]]; then
    break
  fi

  if [[ "$status" == "FAILED" ]]; then
    error_message=$(printf "%s" "$status_response" | jq -r '.error.message // .error // "Unknown fal error"')
    echo "fal request failed: ${error_message}" >&2
    exit 1
  fi

  elapsed=$(( $(date +%s) - start_ts ))
  if (( elapsed > TIMEOUT_SECONDS )); then
    echo "Timed out waiting for fal completion after ${TIMEOUT_SECONDS}s." >&2
    exit 1
  fi

  sleep "$POLL_INTERVAL"
done

result_response=$(curl --fail --max-time 60 -sS "$response_url" -H "Authorization: Key ${FAL_API_KEY}")
image_url=$(printf "%s" "$result_response" | jq -r '.images[0].url // empty')

if [[ -z "$image_url" ]]; then
  echo "fal response missing images[0].url. Response:" >&2
  echo "$result_response" >&2
  exit 1
fi

tmp_raw="$(mktemp "${TMPDIR:-/tmp}/nano-banana-raw.XXXXXX")"
tmp_processed="$(mktemp "${TMPDIR:-/tmp}/nano-banana-processed.XXXXXX")"
trap 'rm -f "$tmp_raw" "$tmp_processed"' EXIT

curl --fail --max-time 60 -sSL "$image_url" -o "$tmp_raw"

if [[ "$NO_RESIZE" -eq 1 ]]; then
  cp "$tmp_raw" "$tmp_processed"
else
  magick "$tmp_raw" -resize "${RESIZE_GEOMETRY}^" -gravity center -extent "${RESIZE_GEOMETRY}" "jpeg:$tmp_processed"
fi

if [[ "$NO_LOGO" -eq 1 ]]; then
  cp "$tmp_processed" "$OUTPUT_PATH"
else
  logo_overlay="$(mktemp "${TMPDIR:-/tmp}/nano-banana-logo.XXXXXX")"
  trap 'rm -f "$tmp_raw" "$tmp_processed" "$logo_overlay"' EXIT
  magick "$LOGO_PATH" -resize "${LOGO_WIDTH}x" -alpha set -channel A -evaluate multiply "$LOGO_OPACITY" "png:$logo_overlay"
  magick "$tmp_processed" "$logo_overlay" -gravity "$LOGO_GRAVITY" -geometry "$LOGO_GEOMETRY" -composite "$OUTPUT_PATH"
fi

echo "Saved ${OUTPUT_PATH}"
if [[ "$NO_RESIZE" -eq 0 ]]; then
  echo "Applied ${RESIZE_GEOMETRY} center-crop."
fi
