# Decisions

## 2026-12-17: Runtime and first model

**Runtime: vLLM**, from NVIDIA's NGC container, because it is built for the Spark's ARM CPU and Blackwell GPU, has an OpenAI-compatible API, and exposes Prometheus metrics at `/metrics` out of the box. That last point matters for phases 3 and 4.

**First model: Qwen3-4B.** Small enough to download quickly on a 100 Mbps link (about 8 GB) and load fast, big enough to give sensible answers. The goal of phase 1 is a working path, not the best model. Bigger models come in the model-expansion phase.

## 2026-12-18: How Prometheus reaches the inference node

**Context.** Prometheus runs on the monitoring node. vLLM and node_exporter
listen on loopback on the inference node. vLLM serves `/metrics` on the
same port as its API, and `/metrics` has no authentication.

**Options.**

1. Open the vLLM and node_exporter ports to the LAN. Simple, but it also
   exposes the inference API and every exporter page, with no auth.
2. Push: a Prometheus agent on the inference node scrapes locally and
   `remote_write`s to the monitoring node. No inbound port, but the
   monitoring node no longer sees a failed scrape directly, and there are
   more moving parts.
3. Pull through a small gateway: nginx on the inference node exposes
   exactly two read-only paths behind basic auth, on the LAN address only,
   and the firewall allows that one port from the monitoring node only.

**Decision.** Option 3.

**Why.** Pull is Prometheus's normal model, and it gives the `up` metric
for free. That matters for phases 6 and 7: "target down" has to be
detectable. The gateway keeps the API and everything else private, and
nothing listens on `0.0.0.0`.

**Not done yet.** The gateway speaks plain HTTP, so the basic-auth password
crosses the LAN unencrypted. TLS comes once there is an internal CA
(experiment 02).

## 2026-12-20: Alert thresholds and where alerts go

**Context.** The spec says thresholds must come from measured data, or
have their reason written down. Baseline (phase 2, confirmed on the
phase 5 dashboard): p95 time to first token about 59 ms, about 24 output
tokens/s, 0 errors in 40 requests, GPU peak 58 °C / 37 W, host memory about
30 of 121 GiB, CPU about 1 %. All with one request at a time.

**Thresholds.**

| Alert | Fires when | Why this number |
|-------|------------|-----------------|
| InferenceServiceDown | vLLM job down, node job up, 1 min | One missed minute is already an outage for a user. |
| NodeExporterDown | node job down, vLLM job up, 2 min | Losing metrics is bad, but the model still works. |
| InferenceNodeUnreachable | both jobs down, 1 min | Same gateway for both, so this is the gateway, network or host. Written so only one of the three "down" alerts fires. |
| ScrapeTargetMissing | a job has no targets, 5 min | Phase 4: a bad targets file gave no error at all. |
| GpuMetricsStale | `gpu.prom` older than 60 s | Four missed 15 s writes. node_exporter keeps serving the old file, so values would look frozen, not missing. |
| InferenceSlowFirstToken | p95 > 0.25 s for 10 min | About 4x baseline, and 0.25 s is a histogram bucket edge, so the estimate is exact there. |
| InferenceSlowTokenRate | under 12 tokens/s for 10 min | Half of baseline. Uses the mean time between tokens, because the buckets around 40 ms are too coarse for a percentile. |
| InferenceErrors | over 5 % of requests end in `error`, 5 min | Baseline is 0. `abort` is left out: that is a client hanging up. |
| InferenceHttp5xx | over 5 % of `/v1` calls return 5xx, 5 min | Only API calls count, so Prometheus's own scrapes can't hide errors. |
| InferenceRequestsQueued | anything waiting for 5 min | Nothing ever waited in the baseline. |
| KvCacheNearlyFull | over 90 % for 5 min | Baseline under 1 %. Requests queue once it's full. |
| GpuHot | over 80 °C for 5 min | 22 °C above the baseline peak. GB10 doesn't report a slowdown temperature, so this is a margin, and GpuThrottled catches the real limit. |
| GpuThrottled | slowdown bit set for 5 min | Baseline is always 0. Idle and application-clock bits are ignored. |
| HostHighCpu | over 90 % for 15 min | vLLM uses about 1 %, so this means something else is running. |
| HostMemoryHigh | over 85 % (10 min), over 95 % (2 min) | Memory is shared by CPU and GPU. 85 % still leaves about 18 GiB. |
| HostDiskLow | under 15 % free (10 min), under 5 % (5 min) | Root disk is 3.7 TB and 2 % used, so this is about a runaway download or logs. |

**No GPU memory alert.** On GB10, nvidia-smi reports GPU memory as N/A.
Host memory and KV cache usage cover it.

**Where alerts go.** Alertmanager runs, but with no notification channel
yet. Alerts are visible in the Alertmanager UI and in the "Alerts" table
on the dashboard. A channel is one more receiver block, added later.

**Not covered yet.** The monitoring node itself has no node_exporter, and
nothing outside it checks that Prometheus is alive. A "dead man's switch"
needs a notification channel first.
