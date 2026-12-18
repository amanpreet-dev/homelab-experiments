# Metrics inventory (phase 3)

Checked on 2026-12-18 against vLLM 0.33.0 (NGC `vllm:26.11-py3`), right
after the phase 2 baseline. vLLM's `/metrics` endpoint exposes 92 metric
series names ([full list](results/metrics/vllm-metric-names.txt),
[sample values](results/metrics/vllm-sample.txt)). GPU and host metrics come from the
exporters in [`exporters/`](exporters/).

"Derived" means it is not a metric of its own but is easy to calculate in
Prometheus from one that is.

## Requests

| Plan asks for | Where it comes from |
|---|---|
| Total requests | `http_requests_total` (by handler and status), `vllm:request_success_total` |
| Successful requests | `vllm:request_success_total{finished_reason=~"stop\|length"}` |
| Failed requests | `vllm:request_success_total{finished_reason=~"error\|abort"}`, `http_requests_total{status=~"5.."}` |
| Request rate, error rate | Derived with `rate()` |
| Queue / load | `vllm:num_requests_running`, `vllm:num_requests_waiting`, `vllm:admission_rejections_total` |

## Latency

| Plan asks for | Where it comes from |
|---|---|
| Total request duration | `vllm:e2e_request_latency_seconds` (histogram) |
| Time to first token | `vllm:time_to_first_token_seconds` (histogram) |
| Time between tokens | `vllm:inter_token_latency_seconds` (histogram) |
| Average latency | Derived: `_sum / _count` |
| Min / max latency | Not available from current runtime. Histograms give percentiles (p50, p95, p99), which are more useful anyway. |
| Extra, not in the plan | Queue, prefill and decode time per request (`vllm:request_queue_time_seconds`, `..._prefill_...`, `..._decode_...`) |

## Tokens

| Plan asks for | Where it comes from |
|---|---|
| Input tokens | `vllm:prompt_tokens_total` |
| Output tokens | `vllm:generation_tokens_total` |
| Total tokens | Derived: sum of the two |
| Tokens per second | Derived: `rate(vllm:generation_tokens_total[1m])` |

## Model

| Plan asks for | Where it comes from |
|---|---|
| Model availability | Prometheus `up` for the scrape target, plus the `/health` endpoint |
| Model state | `vllm:engine_sleep_state`, `vllm:num_requests_running` |
| Model load time | Not available from current runtime. `process_start_time_seconds` gives the start; load time could be measured from start to first healthy check. |
| Memory held by the model | `vllm:kv_cache_usage_perc` (KV cache only), `process_resident_memory_bytes` |

## GPU

From [`exporters/gpu_metrics.py`](exporters/gpu_metrics.py): one
`nvidia-smi` call every 15 s, written to a file that node_exporter serves.
Fields were picked by probing each one on the Spark
([probe output](results/metrics/nvidia-smi-fields.txt)).

| Plan asks for | Metric | GB10 |
|---|---|---|
| Utilisation | `gpu_utilization_percent` | works |
| Temperature | `gpu_temperature_celsius` | works |
| Power | `gpu_power_watts`, `gpu_power_instant_watts` | works |
| Power limit | | `[N/A]` |
| GPU memory used / total | | `[N/A]` (unified memory) |
| Memory temperature, memory clock, fan, ECC | | `[N/A]` |
| Extra: clocks, P-state, slowdown reasons | `gpu_sm_clock_mhz`, `gpu_sm_clock_max_mhz`, `gpu_pstate`, `gpu_clock_event_reasons` | works |
| Exporter health | `gpu_scrape_success`, `gpu_scrape_duration_seconds` | |

`utilization.memory` returns a number (`gpu_memory_utilization_percent`),
but it read 0 at idle. Whether it means anything on unified memory is still
to be checked under load.

NVIDIA's dcgm-exporter is the usual tool for this. I didn't use it because
I couldn't confirm it supports GB10, and a 100-line script covers what the
Spark actually reports.

## Host

| Plan asks for | Where it comes from |
|---|---|
| CPU, RAM, disk, network | node_exporter (`node_cpu_seconds_total`, `node_memory_MemAvailable_bytes`, `node_filesystem_avail_bytes`, `node_network_receive_bytes_total`, ...) |
| CPU frequency | Turned off (`--no-collector.cpufreq`). On the Spark it hangs the whole scrape. |
| Overall memory on GB10 | `node_memory_*`: CPU and GPU share it, so this is the real "is memory running out" signal |

## Worth knowing

- **Prefix caching is on by default.** In the baseline, 1,344 of 1,848
  prompt tokens (73%) were served from the prefix cache, because the same
  prompts ran several times. The ~47 ms time to first token is a warm-cache
  number. A prompt the server hasn't seen before will take a little longer.
- **`/metrics` has no authentication.** It also exposes request counts and
  timing. Right now it is only reachable from the inference node itself.
  How it reaches the monitoring node is a phase 4 decision.
