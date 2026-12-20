#!/usr/bin/env python3
"""Phase 7, test 4: controlled load against the local model.

Runs on the inference host. Uses only the Python standard library and reuses
the streaming client from phase2-baseline.py, so the numbers are comparable.

N workers send requests back to back until the duration is up. Each request
is one row in a CSV, and a summary is printed at the end. Watch the dashboard
while it runs: requests in flight, KV cache, queue, GPU and latency.

It stops on its own. Ctrl+C stops it early and still writes the CSV.

Example:
    ./phase7-load.py --concurrency 4 --duration 300
"""

import argparse
import csv
import datetime as dt
import importlib.util
import json
import os
import pathlib
import statistics
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
DEFAULT_PROMPTS = HERE.parent / "baseline" / "prompts.json"
DEFAULT_OUT = HERE.parent / "results" / "load"

# Reuse the phase 2 client (same request body, same token timing).
_spec = importlib.util.spec_from_file_location("baseline", HERE / "phase2-baseline.py")
baseline = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(baseline)

FIELDS = ["run_id", "worker", "seq", "prompt_id", "start_utc", "http_status", "error",
          "ttft_s", "total_s", "completion_tokens", "output_tok_per_s", "finish_reason"]


def worker(idx, args, prompts, deadline, rows, lock, stop):
    seq = 0
    while time.time() < deadline and not stop.is_set():
        # Workers start on different prompts so they don't move in lockstep.
        prompt = prompts[(idx + seq) % len(prompts)]
        start_utc = dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")
        res = baseline.stream_chat(args.base_url, args.model, prompt, args.timeout)
        times = res["token_times"]
        completion = res["usage"].get("completion_tokens")
        gen_s = times[-1] - times[0] if len(times) > 1 else None
        row = {
            "worker": idx, "seq": seq, "prompt_id": prompt["id"], "start_utc": start_utc,
            "http_status": res["http_status"], "error": res["error"],
            "ttft_s": round(res["ttft_s"], 4) if res["ttft_s"] is not None else "",
            "total_s": round(res["total_s"], 4),
            "completion_tokens": completion if completion is not None else "",
            "output_tok_per_s": round((completion - 1) / gen_s, 2) if completion and gen_s else "",
            "finish_reason": res["finish_reason"],
        }
        with lock:
            rows.append(row)
        seq += 1


def pct(values, q):
    values = sorted(values)
    if not values:
        return None
    k = (len(values) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default=os.environ.get("BASE_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--model", default=os.environ.get("SERVED_MODEL_NAME", "local-model"))
    parser.add_argument("--prompts", type=pathlib.Path, default=DEFAULT_PROMPTS)
    parser.add_argument("--only", default="medium,long,technical",
                        help="comma-separated prompt ids to use (default: %(default)s)")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--duration", type=float, default=300, help="seconds")
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument("--out-dir", type=pathlib.Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    prompt_set = json.loads(args.prompts.read_text())
    wanted = [p.strip() for p in args.only.split(",") if p.strip()]
    prompts = [p for p in prompt_set["prompts"] if p["id"] in wanted]
    if not prompts:
        raise SystemExit(f"no prompts match --only {args.only}")

    run_id = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    print(f"run {run_id}: {args.concurrency} workers for {args.duration:.0f} s, "
          f"prompts {', '.join(p['id'] for p in prompts)}")

    rows, lock, stop = [], threading.Lock(), threading.Event()
    started = time.time()
    deadline = started + args.duration
    threads = [threading.Thread(target=worker, args=(i, args, prompts, deadline, rows, lock, stop), daemon=True)
               for i in range(args.concurrency)]
    for t in threads:
        t.start()
    try:
        while any(t.is_alive() for t in threads):
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nstopping: waiting for requests in flight to finish (Ctrl+C again to abandon them)")
        stop.set()
        for t in threads:
            t.join()
    wall = time.time() - started

    args.out_dir.mkdir(parents=True, exist_ok=True)
    out = args.out_dir / f"load-{run_id}-c{args.concurrency}.csv"
    with out.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        for row in sorted(rows, key=lambda r: r["start_utc"]):
            w.writerow({"run_id": run_id, **row})

    ok = [r for r in rows if r["http_status"] == 200 and not r["error"]]
    ttft = [r["ttft_s"] for r in ok if r["ttft_s"] != ""]
    speed = [r["output_tok_per_s"] for r in ok if r["output_tok_per_s"] != ""]
    tokens = sum(r["completion_tokens"] or 0 for r in ok)
    print(f"\nrequests {len(rows)}, errors {len(rows) - len(ok)}, wall {wall:.0f} s")
    if ttft:
        print(f"time to first token  p50 {pct(ttft, .5) * 1000:.0f} ms   p95 {pct(ttft, .95) * 1000:.0f} ms")
    if speed:
        print(f"per-request speed    median {statistics.median(speed):.1f} tok/s")
    print(f"total output         {tokens / wall:.1f} tok/s across all workers")
    print(f"csv: {out}")


if __name__ == "__main__":
    main()
