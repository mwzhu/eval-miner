#!/usr/bin/env bash
# Feeds an exported infra-review eval set to the consumer's own `curate` CLI.
# Usage: check_infra_review_export.sh <export_dir> <platform_checkout>
# <platform_checkout> is a checkout of braincompany/platform that contains
# services/knowledge_brain/skills/skill_capture/evals/infra_review (draft PR #29724).
set -euo pipefail

export_dir=$(cd "$1" && pwd)
consumer=$(cd "$2" && pwd)
skills="$consumer/services/knowledge_brain/skills"
out="$(mktemp -d)/curated"

args=()
while IFS= read -r id; do
  args+=(--case-id "$id")
done < <(python3 -c 'import json,sys
for line in open(sys.argv[1]):
    if line.strip():
        print(json.loads(line)["id"])' "$export_dir/cases.jsonl")

if [ "${#args[@]}" -eq 0 ]; then
  echo "no cases in $export_dir/cases.jsonl" >&2
  exit 2
fi

cd "$skills"
uv run --project ../../eval-runner --frozen --no-default-groups \
  python -m skill_capture.evals.infra_review.curate \
  --cases "$export_dir/cases.jsonl" --labels "$export_dir/labels.json" \
  "${args[@]}" \
  --window-start 2000-01-01T00:00:00+00:00 --window-end 2100-01-01T00:00:00+00:00 \
  --output "$out"
echo "consumer manifest: $out/manifest.json"
