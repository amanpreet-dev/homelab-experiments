#!/usr/bin/env python3
"""Phase 2 baseline: run fixed prompts against the local model and record timings.

Runs on the inference host. Uses only the Python standard library.

For every request it records time to first token, total time, token counts,
output tokens per second, and a snapshot of GPU and host resources taken
while the request was running. Results go to one CSV per run.

Example:
    ./phase2-baseline.py --runs 3
"""

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import pathlib
import statistics
import subprocess
import threading
import time
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
DEFAULT_PROMPTS = HERE.parent / "baseline" / "prompts.json"
DEFAULT_OUT = HERE.parent / "results" / "baseline"

FIELDS = [
    "run_id", "prompt_set_version", "prompt_set_sha256", "model", "prompt_id",
    "iteration", "warmup", "start_utc", "end_utc", "http_status", "error",
    "ttft_s", "total_s", "prompt_tokens", "completion_tokens", "total_tokens",
    "output_tok_per_s", "mean_itl_ms", "finish_reason",
    "gpu_util_max_pct", "gpu_temp_max_c", "gpu_power_max_w", "vllm_gpu_mem_mib",
    "cpu_util_avg_pct", "host_mem_used_gib_max",
]


# ---------- resource sampling -------------------------------------------------

def read_cpu_times():
    with open("/proc/stat") as f:
        parts = f.readline().split()[1:]
    values = list(map(int, parts))
    idle = values[3] + values[4]  # idle + iowait
    return idle, sum(values)


def host_mem_used_gib():
    info = {}
    with open("/proc/meminfo") as f:
        for line in f:
            key, rest = line.split(":", 1)
            info[key] = int(rest.split()[0])  # kB
    return (info["MemTotal"] - info["MemAvailable"]) / 1024 / 1024


def nvidia_smi(query, kind="gpu"):
    flag = "--query-gpu" if kind == "gpu" else "--query-compute-apps"
    out = subprocess.run(
        ["nvidia-smi", f"{flag}={query}", "--format=csv,noheader,nounits"],
        capture_output=True, text=True, timeout=10, check=True,
    ).stdout
    return [line.split(", ") for line in out.strip().splitlines() if line.strip()]


def to_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None  # e.g. "[N/A]" on GB10


class Sampler(threading.Thread):
    """Samples GPU and host memory every `interval` seconds while a request runs."""

    def __init__(self, interval=0.5):
        super().__init__(daemon=True)
        self.interval = interval
        self.stop_event = threading.Event()
        self.gpu_util, self.gpu_temp, self.gpu_power, self.host_mem = [], [], [], []
        self.errors = set()

    def run(self):
        while not self.stop_event.is_set():
            try:
                util, temp, power = nvidia_smi("utilization.gpu,temperature.gpu,power.draw")[0]
                for bucket, value in ((self.gpu_util, util), (self.gpu_temp, temp), (self.gpu_power, power)):
                    number = to_float(value)
                    if number is not None:
                        bucket.append(number)
            except Exception as exc:  # recorded, not hidden
                self.errors.add(f"nvidia-smi: {exc}")
            self.host_mem.append(host_mem_used_gib())
            self.stop_event.wait(self.interval)

    def stop(self):
        self.stop_event.set()
        self.join()


def vllm_gpu_mem_mib():
    """Per-process GPU memory. GB10 has no total, but it does report this."""
    try:
        rows = nvidia_smi("process_name,used_memory", kind="apps")
    except Exception:
        return None
    total = sum(to_float(mem) or 0 for name, mem in rows if "VLLM" in name.upper())
    return round(total) if total else None


# ---------- one request ---------------------------------------------------------

def stream_chat(base_url, model, prompt, timeout):
    body = {
        "model": model,
        "messages": prompt["messages"],
        "max_tokens": prompt["max_tokens"],
        "temperature": 0,
        "seed": 42,
        "stream": True,
        "stream_options": {"include_usage": True},
        # Qwen3 thinks out loud by default; keep answers comparable run to run.
        "chat_template_kwargs": {"enable_thinking": False},
    }
    req = urllib.request.Request(
        f"{base_url}/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    result = {"http_status": None, "error": "", "ttft_s": None, "usage": {}, "finish_reason": "",
              "token_times": []}
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            result["http_status"] = resp.status
            for raw in resp:
                line = raw.decode().strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                chunk = json.loads(data)
                if chunk.get("usage"):
                    result["usage"] = chunk["usage"]
                for choice in chunk.get("choices", []):
                    if choice.get("delta", {}).get("content"):
                        now = time.perf_counter()
                        if result["ttft_s"] is None:
                            result["ttft_s"] = now - start
                        result["token_times"].append(now)
                    if choice.get("finish_reason"):
                        result["finish_reason"] = choice["finish_reason"]
    except urllib.error.HTTPError as exc:
        result["http_status"] = exc.code
        result["error"] = exc.read().decode(errors="replace")[:200]
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"[:200]
    result["total_s"] = time.perf_counter() - start
    return result


def measure(base_url, model, prompt, timeout):
    idle0, total0 = read_cpu_times()
    sampler = Sampler()
    sampler.start()
    start_utc = dt.datetime.now(dt.timezone.utc)
    res = stream_chat(base_url, model, prompt, timeout)
    end_utc = dt.datetime.now(dt.timezone.utc)
    sampler.stop()
    idle1, total1 = read_cpu_times()

    usage = res["usage"]
    completion = usage.get("completion_tokens")
    times = res["token_times"]
    gen_s = times[-1] - times[0] if len(times) > 1 else None
    itl = [b - a for a, b in zip(times, times[1:])]

    def peak(values):
        return round(max(values), 1) if values else ""

    return {
        "start_utc": start_utc.isoformat(timespec="milliseconds"),
        "end_utc": end_utc.isoformat(timespec="milliseconds"),
        "http_status": res["http_status"],
        "error": res["error"] or "; ".join(sorted(sampler.errors)),
        "ttft_s": round(res["ttft_s"], 4) if res["ttft_s"] is not None else "",
        "total_s": round(res["total_s"], 4),
        "prompt_tokens": usage.get("prompt_tokens", ""),
        "completion_tokens": completion if completion is not None else "",
        "total_tokens": usage.get("total_tokens", ""),
        # Decode speed: tokens after the first, over the time between first and last token.
        "output_tok_per_s": round((completion - 1) / gen_s, 2) if completion and gen_s else "",
        "mean_itl_ms": round(statistics.mean(itl) * 1000, 2) if itl else "",
        "finish_reason": res["finish_reason"],
        "gpu_util_max_pct": peak(sampler.gpu_util),
        "gpu_temp_max_c": peak(sampler.gpu_temp),
        "gpu_power_max_w": peak(sampler.gpu_power),
        "vllm_gpu_mem_mib": vllm_gpu_mem_mib() or "",
        "cpu_util_avg_pct": round(100 * (1 - (idle1 - idle0) / (total1 - total0)), 1) if total1 > total0 else "",
        "host_mem_used_gib_max": peak(sampler.host_mem),
    }


# ---------- main ----------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default=os.environ.get("BASE_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--model", default=os.environ.get("SERVED_MODEL_NAME", "local-model"))
    parser.add_argument("--prompts", type=pathlib.Path, default=DEFAULT_PROMPTS)
    parser.add_argument("--runs", type=int, default=3, help="measured runs per prompt")
    parser.add_argument("--warmup", type=int, default=1, help="unmeasured runs per prompt, recorded but flagged")
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument("--out-dir", type=pathlib.Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    raw = args.prompts.read_bytes()
    prompt_set = json.loads(raw)
    sha = hashlib.sha256(raw).hexdigest()[:12]
    run_id = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    out_path = args.out_dir / f"baseline-{run_id}.csv"

    print(f"run {run_id}: {len(prompt_set['prompts'])} prompts x ({args.warmup} warmup + {args.runs} runs)")
    print(f"prompt set v{prompt_set['version']} sha256:{sha}, model {args.model}, writing {out_path}\n")

    rows, failures = [], 0
    with out_path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        for prompt in prompt_set["prompts"]:
            for i in range(args.warmup + args.runs):
                warm = i < args.warmup
                row = {
                    "run_id": run_id, "prompt_set_version": prompt_set["version"], "prompt_set_sha256": sha,
                    "model": args.model, "prompt_id": prompt["id"],
                    "iteration": i - args.warmup + 1 if not warm else 0, "warmup": warm,
                    **measure(args.base_url, args.model, prompt, args.timeout),
                }
                writer.writerow(row)
                f.flush()
                ok = row["http_status"] == 200 and not row["error"]
                failures += 0 if ok else 1
                if not warm:
                    rows.append(row)
                print(f"{prompt['id']:<11} {'warmup' if warm else 'run ' + str(row['iteration'])}: "
                      f"HTTP {row['http_status']} ttft {row['ttft_s']}s total {row['total_s']}s "
                      f"out {row['completion_tokens']} tok @ {row['output_tok_per_s']} tok/s"
                      + ("" if ok else f"  ERROR {row['error']}"))

    print("\nmedian per prompt (measured runs only)")
    print(f"{'prompt':<11} {'ttft_s':>8} {'total_s':>8} {'out_tok':>8} {'tok/s':>8}")
    for prompt in prompt_set["prompts"]:
        mine = [r for r in rows if r["prompt_id"] == prompt["id"] and r["http_status"] == 200]

        def med(key):
            values = [r[key] for r in mine if r[key] != ""]
            return round(statistics.median(values), 3) if values else "-"

        print(f"{prompt['id']:<11} {med('ttft_s'):>8} {med('total_s'):>8} {med('completion_tokens'):>8} "
              f"{med('output_tok_per_s'):>8}")
    print(f"\nerrors: {failures}")
    print(f"results: {out_path}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
