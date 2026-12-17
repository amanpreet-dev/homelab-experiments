# Decisions

## 2026-12-17: Runtime and first model

**Runtime: vLLM**, from NVIDIA's NGC container, because it is built for the Spark's ARM CPU and Blackwell GPU, has an OpenAI-compatible API, and exposes Prometheus metrics at `/metrics` out of the box. That last point matters for phases 3 and 4.

**First model: Qwen3-4B.** Small enough to download quickly on a 100 Mbps link (about 8 GB) and load fast, big enough to give sensible answers. The goal of phase 1 is a working path, not the best model. Bigger models come in the model-expansion phase.
