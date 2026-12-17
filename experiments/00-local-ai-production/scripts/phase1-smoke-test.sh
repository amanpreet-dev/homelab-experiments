#!/usr/bin/env bash
# Phase 1 smoke test: is the model up, on the GPU, and answering?
# Run on the inference host. Prints evidence for the experiment log.
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"
MODEL="${SERVED_MODEL_NAME:-local-model}"

echo "== health"
curl -fsS -o /dev/null -w "HTTP %{http_code}\n" "$BASE_URL/health"

echo "== models"
curl -fsS "$BASE_URL/v1/models"
echo

echo "== one prompt"
curl -fsS "$BASE_URL/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -d "{\"model\":\"$MODEL\",\"messages\":[{\"role\":\"user\",\"content\":\"In one sentence, what is a homelab?\"}],\"max_tokens\":200,\"chat_template_kwargs\":{\"enable_thinking\":false}}" \
  -w "\nHTTP %{http_code}, total %{time_total}s\n"

echo "== runtime"
docker inspect exp00-vllm --format 'image={{.Config.Image}} started={{.State.StartedAt}} health={{.State.Health.Status}}'
docker exec exp00-vllm python3 -c 'import vllm; print("vllm", vllm.__version__)'

echo "== gpu and memory (GB10 reports GPU memory as N/A, so check host memory too)"
nvidia-smi --query-gpu=name,driver_version,utilization.gpu,temperature.gpu,power.draw --format=csv
nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv
free -h
