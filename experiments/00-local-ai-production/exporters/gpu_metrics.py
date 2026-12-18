#!/usr/bin/env python3
"""GPU metrics for node_exporter's textfile collector.

Every INTERVAL seconds, runs one `nvidia-smi --query-gpu` call and writes the
result in Prometheus text format to OUT_FILE. node_exporter serves the file
alongside the host metrics, so there is no extra port.

Only fields that return a value on the DGX Spark (GB10) are queried. The
probe that chose them is in results/metrics/nvidia-smi-fields.txt. Memory
fields are left out on purpose: GB10 has unified memory, so nvidia-smi
reports them as [N/A]. Host memory comes from node_exporter instead.

Standard library only.
"""

import os
import subprocess
import time

INTERVAL = float(os.environ.get("INTERVAL_SECONDS", "15"))
OUT_FILE = os.environ.get("OUT_FILE", "/textfile/gpu.prom")

# (nvidia-smi field, metric name, help text)
FIELDS = [
    ("utilization.gpu", "gpu_utilization_percent", "GPU utilisation in percent."),
    ("utilization.memory", "gpu_memory_utilization_percent", "Memory controller utilisation in percent."),
    ("temperature.gpu", "gpu_temperature_celsius", "GPU temperature in degrees Celsius."),
    ("power.draw", "gpu_power_watts", "GPU power draw in watts (averaged by the driver)."),
    ("power.draw.instant", "gpu_power_instant_watts", "GPU power draw in watts (instant reading)."),
    ("clocks.sm", "gpu_sm_clock_mhz", "Current SM clock in MHz."),
    ("clocks.max.sm", "gpu_sm_clock_max_mhz", "Maximum SM clock in MHz."),
    ("pstate", "gpu_pstate", "Performance state, 0 (P0, maximum) to 15 (P15, minimum)."),
    ("clocks_event_reasons.active", "gpu_clock_event_reasons", "Bitmask of active clock slowdown reasons. 0 means none."),
]
IDENTITY = ["index", "name", "uuid", "driver_version"]


def parse_value(field, raw):
    raw = raw.strip()
    if raw in ("", "N/A", "[N/A]", "[Not Supported]"):
        return None
    if field == "pstate":  # "P0" -> 0
        return float(raw.lstrip("P"))
    if raw.startswith("0x"):
        return float(int(raw, 16))
    return float(raw)


def label(value):
    return value.strip().replace("\\", "\\\\").replace('"', '\\"')


def collect():
    query = ",".join(IDENTITY + [f for f, _, _ in FIELDS])
    started = time.monotonic()
    out = subprocess.run(
        ["nvidia-smi", f"--query-gpu={query}", "--format=csv,noheader,nounits"],
        capture_output=True, text=True, timeout=10, check=True,
    ).stdout
    duration = time.monotonic() - started

    samples = {name: [] for _, name, _ in FIELDS}
    info = []
    for row in out.strip().splitlines():
        cols = [c.strip() for c in row.split(",")]
        index, gpu_name, uuid, driver = cols[:4]
        labels = f'gpu="{label(index)}",uuid="{label(uuid)}"'
        info.append(f'gpu_info{{{labels},name="{label(gpu_name)}",driver_version="{label(driver)}"}} 1')
        for (field, name, _), raw in zip(FIELDS, cols[4:]):
            value = parse_value(field, raw)
            if value is not None:
                samples[name].append(f"{name}{{{labels}}} {value:g}")

    body = []
    for _, name, help_text in FIELDS:
        if samples[name]:
            body += [f"# HELP {name} {help_text}", f"# TYPE {name} gauge", *samples[name]]
    body += ["# HELP gpu_info GPU identity. Always 1.", "# TYPE gpu_info gauge", *info]
    return body, duration


def write(lines):
    tmp = OUT_FILE + ".tmp"
    with open(tmp, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, OUT_FILE)  # atomic, so node_exporter never reads half a file


def main():
    print(f"writing {OUT_FILE} every {INTERVAL:g}s", flush=True)
    while True:
        try:
            body, duration = collect()
            success = 1
        except Exception as exc:  # logged and exported, never hidden
            print(f"nvidia-smi failed: {exc}", flush=True)
            body, duration, success = [], 0.0, 0
        write(body + [
            "# HELP gpu_scrape_success 1 if the last nvidia-smi call worked, else 0.",
            "# TYPE gpu_scrape_success gauge",
            f"gpu_scrape_success {success}",
            "# HELP gpu_scrape_duration_seconds Time the last nvidia-smi call took.",
            "# TYPE gpu_scrape_duration_seconds gauge",
            f"gpu_scrape_duration_seconds {duration:.4f}",
            "# HELP gpu_scrape_timestamp_seconds Unix time of the last attempt.",
            "# TYPE gpu_scrape_timestamp_seconds gauge",
            f"gpu_scrape_timestamp_seconds {time.time():.0f}",
        ])
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
