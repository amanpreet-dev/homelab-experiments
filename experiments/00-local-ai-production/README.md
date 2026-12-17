# Experiment 00: Local AI in production

> Status: in progress (started 2026-12-17)

## Goal

Run a local LLM on home hardware the way you would run it in production, and write down what it takes.

## Setup

- **Inference node:** NVIDIA DGX Spark (GB10) running vLLM
- **Monitoring node:** a small Ubuntu server (Prometheus and Grafana, later)
- Hostnames, IPs and credentials are replaced by placeholders such as `SPARK_HOST`. Copy `.env.example` to `.env` and fill in your own values.

## Phases

| Phase | What | Status |
|------:|------|--------|
| 0 | Environment validation | done (2026-12-17) |
| 1 | Serve one small model with vLLM | done (2026-12-17) |
| 2 | Inference baseline | next |
| 3 | Inference metrics | planned |
| 4 | Prometheus on a separate monitoring node | planned |
| 5 | Grafana dashboard | planned |
| 6 | Alerts | planned |
| 7 | Failure injection | planned |

## Phase 0 notes

- Inference node: Ubuntu 24.04, NVIDIA driver 580, CUDA 13.0, 20 CPU cores, 128 GB unified memory shared by CPU and GPU.
- `nvidia-smi` shows GPU memory as "Not Supported" on GB10. Memory metrics have to come from host memory and vLLM's own KV-cache metrics.
- Monitoring node: Ubuntu 24.04, 4 cores, 32 GB RAM, Docker, no monitoring stack yet.

## Phase 1 notes

| What | Value |
|------|-------|
| Model | `Qwen/Qwen3-4B`, served as `local-model`, 8k context |
| Runtime | vLLM 0.33.0 (dev build) in `nvcr.io/nvidia/vllm:26.11-py3` |
| GPU memory | 23,711 MiB for the vLLM process (`--gpu-memory-utilization 0.2`) |
| Host memory | 30 GiB used, 91 GiB still available |
| First prompt | 23 tokens in, 28 out, 1.16 s end to end, HTTP 200 |
| GPU at idle after the test | 37 °C, 10.6 W |

Things that tripped me up:

- `nvidia-smi` can't show total GPU memory on GB10, but it does show per-process memory. That gives a usable number for the vLLM process.

## Run it (phase 1)

On the inference node:

```bash
cd inference
cp .env.example .env        # edit values
docker compose up -d
docker compose logs -f vllm # wait for "Application startup complete"
../scripts/phase1-smoke-test.sh
```

## Results

_Coming soon._

## Blog post

_Link coming soon._
