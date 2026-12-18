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
