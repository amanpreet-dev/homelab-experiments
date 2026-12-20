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
| 2 | Inference baseline | done (2026-12-18) |
| 3 | Inference metrics | done (2026-12-18) |
| 4 | Prometheus on a separate monitoring node | done (2026-12-18) |
| 5 | Grafana dashboard | done (2026-12-18) |
| 6 | Alerts | done (2026-12-20) |
| 7 | Failure injection | done (2026-12-20) |
| 8 | Diagnosis agent (read-only tools, local model) | next |
| 9 | Human-approved remediation, end-to-end failure test | planned |
| - | Performance experiment and a second model | planned |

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

## Phase 2 notes

Two baseline runs on 2026-12-18, 30 measured requests plus 10 warm-ups,
0 errors. The two runs agree within about 0.5%. Raw data:
[`results/baseline/`](results/baseline/).

Medians across both runs (Qwen3-4B, one request at a time):

| Prompt | In tokens | Out tokens | Time to first token | Total | Output speed |
|--------|----------:|-----------:|--------------------:|------:|-------------:|
| short | 29 | 13 | 47 ms | 0.54 s | 26.6 tok/s |
| medium | 37 | 84 | 47 ms | 3.47 s | 24.6 tok/s |
| long | 60 | 1024 (limit) | 47 ms | 42.7 s | 24.0 tok/s |
| technical | 49 | 512 (limit) | 54 ms | 21.4 s | 24.0 tok/s |
| structured | 56 | 46 | 47 ms | 1.92 s | 24.6 tok/s |

While generating, the GPU sat at 96% utilisation, drew about 37 W and
peaked at 58 °C. CPU stayed around 1%. vLLM held 23,889 MiB of GPU memory,
and host memory in use stayed at 30 GiB.

What this says:

- The first token arrives in about 50 ms no matter the prompt. Short
  prompts don't cost much to read in.
- After that, it's a steady ~24 tokens per second. A long answer is slow
  because it's long, not because anything is struggling.
- My guess (not measured): every new token means reading the model's
  ~8 GB of weights from memory. At the Spark's ~273 GB/s, that caps this
  model at roughly 34 tok/s, so 24 is about 70% of the ceiling. A bigger
  model will be slower. A quantized one should be faster.
- The long and technical prompts hit their token limit, so their answers
  are cut off. That's fine for timing, and it's recorded in the CSV as
  `finish_reason=length`.

## Phase 3 notes

Full mapping of the plan's metrics to real ones: [`metrics.md`](metrics.md).

- vLLM's `/metrics` already covers requests, latency histograms (including
  time to first token and time between tokens) and token counts.
- GPU and host metrics come from [`exporters/`](exporters/): node_exporter,
  plus a ~100-line Python script that writes `nvidia-smi` readings to a file
  node_exporter serves. Only 9 of the 17 GPU fields I probed return a value
  on GB10. All the memory fields come back `[N/A]`.
- node_exporter's `cpufreq` collector never returns on the Spark, and
  because it runs inside every scrape, the whole `/metrics` request hung.
  I found it by adding collectors to one request one at a time until it
  stuck, then turned it off. The full scrape now takes 46 ms.
- Under a baseline run the GPU went from 0% to 96% utilisation, about
  11 W to 37 W, and 35 °C to 58 °C. About 90 seconds after the run it
  was back to 11 W and 43 °C.

## Phase 4 notes

Prometheus 3.13 (LTS) runs on the monitoring node and pulls from the
inference node every 15 s. Why pull, and why through a gateway:
[`decisions.md`](decisions.md).

```text
monitoring node                         inference node
Prometheus ──basic auth, :9180──▶ nginx metrics-gateway (LAN IP only)
                                   ├─ /metrics/vllm ─▶ vLLM        127.0.0.1:8000
                                   └─ /metrics/node ─▶ node_exporter 127.0.0.1:9100
                                                         └─ gpu.prom ◀─ gpu-metrics
```

- The firewall on the inference node allows the gateway port from the
  monitoring node only. The vLLM API and node_exporter stay on loopback.
- Targets carry `instance="spark"`, so no IP ends up in labels or
  dashboards.
- Prometheus data lives on its own LVM volume, capped at 20 GB / 30 days,
  so it can't fill the root disk.
- `scrape_timeout` is 10 s, so a hung exporter (like `cpufreq` in phase 3)
  shows up as a failed scrape.

What went wrong first: every file and folder I copied over was
owner-only (`600`/`700`), and Prometheus runs as `nobody`. The config file
failed loudly. The targets folder failed quietly: Prometheus just found
no targets and only said so in its log. It also didn't notice the fix
until a restart, because the file watch had failed at startup.

## Phase 5 notes

Grafana 13.4 runs next to Prometheus on the monitoring node, on
`127.0.0.1:3000` only. Nothing in it was clicked together: the data
source, the folder and the dashboard all come from files under
[`monitoring/grafana/`](monitoring/grafana/), so a fresh `docker compose up`
gives the same Grafana every time.

- One dashboard, "Local AI on DGX Spark", 26 panels in six rows:
  overview, inference, model, GPU, system, monitoring health. Each
  panel's description is the question it answers ("Is the GPU slowing
  itself down?").
- The admin password is read from a git-ignored file
  (`GF_SECURITY_ADMIN_PASSWORD__FILE`), not from an env var in compose.
  Sign-up and anonymous access are off.
- To look at it from a laptop I use an SSH tunnel
  (`ssh -L 3000:127.0.0.1:3000 ...`), so the port never opens on the LAN.
- GPU memory has no panel. On the GB10 it is shared with the CPU and
  nvidia-smi reports it as N/A, so "Memory used (CPU + GPU)" uses host memory and
  vLLM's KV cache usage instead.

With one baseline run going through, every panel had data. A few numbers
from that run: TTFT p50 about 50 ms (p95 about 60 ms), time between tokens
p50 about 37 ms, roughly 24 tokens/s, prefix cache hits 70 to 83 %, KV
cache under 1 % (one request at a time), GPU 96 % at about 36 W and up to
54 °C, no clock slowdown. Prometheus scrapes take 10 to 50 ms.

The dashboard under load (phase 7, 4 then 16 then 64 requests at once):

![Overview and inference rows during the load test](images/phase7-load-overview.png)

## Phase 6 notes

23 alert rules in [`monitoring/rules/exp00-alerts.yml`](monitoring/rules/exp00-alerts.yml),
each with its threshold reason in [`decisions.md`](decisions.md), and
14 unit tests next to them (`promtool test rules`). Alertmanager runs
with no notification channel yet: alerts show in its UI and in the
dashboard's "Alerts" table.

- The three "down" alerts (vLLM, node_exporter, the whole node) are
  written so only one fires. Both jobs go through the same gateway, so
  "both down" means gateway, network or host, not two separate problems.
- `ScrapeTargetMissing` exists because of phase 4: a targets file
  Prometheus can't read gives no error, just no targets.
- Latency alerts only evaluate while there is traffic. With no requests
  the rates are 0/0 and nothing fires.
- There is no GPU memory alert. GB10 doesn't report it, so host memory
  and KV cache cover it.

## Phase 7 notes

Five controlled failures, run one at a time on 2026-12-20. Every alert
that was supposed to fire did, and nothing else fired with it.

| Test | What I did | What happened |
|------|------------|---------------|
| 1. Stop vLLM | `docker compose stop vllm` | `InferenceServiceDown` firing 73 s later. The gateway log shows 502 for `/metrics/vllm` and 200 for `/metrics/node`. |
| 3. Restart vLLM | `docker compose start vllm` | Serving again in 45 s (weights load in 3.2 s from cache). Alert cleared. |
| 2. Stop node_exporter | `docker compose stop node-exporter` | `NodeExporterDown` fired. GPU and system panels went blank, inference panels kept working. |
| 2b. Stop the GPU script | `docker compose stop gpu-metrics` | `GpuMetricsStale` firing 2 min 14 s later. |
| 4. Load | `scripts/phase7-load.py` at 4, 16 and 64 concurrent requests, 3 min each | 0 errors, nothing queued (table below). |
| 5. Memory pressure | A container capped at 80 GB holding 76 GiB for 13 min | Memory went from 30 to 106 of 121 GiB (87 %). `HostMemoryHigh` fired after 10 min, cleared when the container exited. Swap untouched. |

Test 1, vLLM stopped: one critical alert, nothing else.

![Alertmanager showing InferenceServiceDown](images/phase7-alert-inference-service-down.png)

Test 5, memory held at 87 % for 13 minutes, and the warning that fired after the 10-minute window:

![Memory used during the pressure test](images/phase7-memory-pressure.png)

![Prometheus showing HostMemoryHigh firing](images/phase7-alert-host-memory-high.png)

Load results (Qwen3-4B, prompts `medium`, `long`, `technical`):

| Concurrent | TTFT p50 / p95 | Per request | Total output |
|-----------:|---------------:|------------:|-------------:|
| 1 | 60 / 78 ms | 24.1 tok/s | 24.0 tok/s |
| 4 | 104 / 166 ms | 29.1 tok/s | 111 tok/s |
| 16 | 118 / 412 ms | 26.2 tok/s | 408 tok/s |
| 64 | 176 / 1,463 ms | 19.3 tok/s | 1,154 tok/s |

What I learned:

- **A stopped exporter can look healthy.** node_exporter keeps serving
  the last `gpu.prom` after the GPU script stops, so the values freeze
  instead of disappearing. The dashboard's "GPU exporter" tile only
  checked "did the last reading work?" and would have stayed green. It
  now also checks that the reading is under 60 s old.
- **GPU utilisation is not a load signal.** It read 96 % with 1 request
  and with 64, while throughput differed by about 48x. Power (32 W at 4,
  about 37 W at 16, 50 to 65 W at 64) followed the real load.

  ![Model and GPU rows during the load test](images/phase7-load-model-gpu.png)
- **Batching is nearly free on this model.** Up to 16 requests the time
  between tokens stayed around 37 ms. The KV cache (104,656 tokens) never
  went above about 45 %.
- **vLLM's own latency is not what the user sees.** At 64 requests the
  load script measured a p95 time to first token of 1.46 s, but vLLM's
  metric (which the dashboard and `InferenceSlowFirstToken` use) stayed
  around 0.24 s, just under the 0.25 s threshold. The alert never even
  went pending. The extra second is spent outside vLLM's timer, most
  likely in its API server streaming 64 responses at once. Not proven
  yet, but it means this alert can miss what users feel.
- GPU temperature reached about 70 °C under the heaviest load, 10 °C
  under the `GpuHot` threshold.
- **Open question: 4 requests ran faster each than 1.** About 29 tok/s
  per request at 4, against 24 alone, for every prompt. A control run
  with 1 request on the same day gave 24.1 tok/s, so it isn't the restart.
  The SM clock was the same within 2 %, so it isn't GPU boost either.
  My guess is memory clock scaling with load (decode is limited by memory
  bandwidth, and GB10 doesn't report its memory clock), or a fixed
  per-step overhead in vLLM that more requests hide. Not proven.

## Run it (phase 1)

On the inference node:

```bash
cd inference
cp .env.example .env        # edit values
docker compose up -d
docker compose logs -f vllm # wait for "Application startup complete"
../scripts/phase1-smoke-test.sh
```

## Run it (phase 2: baseline)

Five fixed prompts in [`baseline/prompts.json`](baseline/prompts.json):
short, medium, long, technical and structured (JSON). Each prompt gets one
warm-up request (recorded, flagged, left out of the summary) and three
measured runs, sent one at a time with `temperature 0` and a fixed seed.

On the inference node, with the model running:

```bash
python3 scripts/phase2-baseline.py --runs 3
```

Each run writes `results/baseline/baseline-<UTC time>.csv` with one row per
request: time to first token, total time, token counts, output tokens per
second, mean time between tokens, and peak GPU utilisation, temperature,
power, vLLM GPU memory, average CPU and peak host memory during the request.
Run it at least twice to check that the numbers repeat.

## Run it (phase 3: exporters)

On the inference node:

```bash
cd exporters
docker compose up -d
curl -s 127.0.0.1:9100/metrics | grep -E '^gpu_'
```

## Run it (phases 4 and 5: Prometheus and Grafana)

On the monitoring node, in `monitoring/` (secrets and target file set up as
described in the phase 4 notes):

```bash
docker compose up -d
```

From the laptop, open both UIs through SSH:

```bash
ssh -L 9090:127.0.0.1:9090 -L 3000:127.0.0.1:3000 <monitoring-node>
```

Grafana is at `http://localhost:3000`. The data source and the
"Local AI on DGX Spark" dashboard are loaded from
[`monitoring/grafana/`](monitoring/grafana/), so there is nothing to click
together by hand. Every panel's description says which question it answers.

## Run it (phase 6: alerts)

The rules are in [`monitoring/rules/exp00-alerts.yml`](monitoring/rules/exp00-alerts.yml),
with the reason for every threshold in [`decisions.md`](decisions.md).
They have unit tests. Run them before deploying:

```bash
cd monitoring
docker run --rm -v "$PWD/rules:/rules:ro" --entrypoint promtool \
  prom/prometheus:v3.13.7 test rules /rules/exp00-alerts.test.yml
```

Then start Alertmanager and reload Prometheus:

```bash
docker compose up -d
```

Alertmanager is at `http://localhost:9093` through the SSH tunnel
(add `-L 9093:127.0.0.1:9093`). Prometheus lists every rule and its
state under Alerts. The dashboard's "Alerts" table shows anything
pending or firing.

## Run it (phase 7: load)

On the inference node:

```bash
python3 scripts/phase7-load.py --concurrency 16 --duration 180
```

N workers send requests back to back for the given time. Each request is
one row in `results/load/load-<UTC time>-c<N>.csv`, and a summary is
printed at the end. Ctrl+C stops early and still writes the CSV.

## Results

_Coming soon._

## Blog post

_Link coming soon._
