"""Model metadata, KV budgeting and engine startup diagnostics."""
import os
import re
import subprocess
import threading
import time

GIB = 1024 ** 3
META_KEYS = {"context_length", "embedding_length", "attention.head_count",
             "attention.head_count_kv", "attention.key_length", "attention.value_length",
             "attention.kv_lora_rank", "attention.full_attention_interval", "full_attention_interval"}


class ModelProfile(tuple):
    """Preserve the existing seven-field interface for callers."""
    def __new__(cls, fields, metadata):
        obj = super().__new__(cls, fields)
        obj.metadata = metadata
        return obj


def kv_bytes(profile, q4=False):
    blocks, _, _, _, _, _, mla = profile
    meta = getattr(profile, "metadata", {})
    heads = meta.get("attention.head_count", 0)
    kv_heads = meta.get("attention.head_count_kv", 0)
    width = meta.get("embedding_length", 0) // max(1, heads)
    k = meta.get("attention.key_length", width)
    v = meta.get("attention.value_length", width)
    interval = meta.get("attention.full_attention_interval", meta.get("full_attention_interval", 1))
    if not mla and heads and kv_heads and k and v:
        layers = (blocks + interval - 1) // interval
        return max(1, layers * kv_heads * (k + v) * (18 if q4 else 34) / 32)
    if mla:
        rank = meta.get("attention.kv_lora_rank", 0)
        if rank:
            return blocks * (max(rank, meta.get("attention.key_length", rank + 64))) * (18 if q4 else 34) / 32
        return blocks * (320 if q4 else 600)
    return max(1, blocks) * (4608 if q4 else 8704)


def fit_context(profile, requested, slots, budget_gib, q4):
    # -c is shared by the slots. The trained context limit applies per sequence.
    trained = getattr(profile, "metadata", {}).get("context_length", requested)
    per_slot = min(requested // slots, trained, int(max(0, budget_gib) * GIB / kv_bytes(profile, q4)) // slots)
    if per_slot < 256:
        raise ValueError("Insufficient memory for the requested slot count")
    return slots * (per_slot // 256 * 256)


def compare_cache(command, env=None):
    """Measure two feasible cache sizes on loopback with identical inference settings."""
    import json
    import socket
    import statistics
    import urllib.request
    import urllib.error

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    cache_index = command.index("--moe-cache-mib") + 1
    planned = int(command[cache_index])
    if planned < 512:
        return command
    # Round 75% to the nearest 256 MiB, keeping the smaller trial distinct.
    smaller = min(planned - 256, (planned * 3 + 512) // 1024 * 256)
    print(f"[Cache test] Comparing {planned} and {smaller} MiB", flush=True)
    scores = {}
    for mib in (planned, smaller):
        trial = list(command)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        trial[cache_index] = str(mib)
        trial[trial.index("--port") + 1] = str(port)
        trial[trial.index("--host") + 1] = "127.0.0.1"
        if "--log-file" in trial:
            i = trial.index("--log-file")
            del trial[i:i + 2]
        url = f"http://127.0.0.1:{port}"
        body = json.dumps({"prompt": "List the integers from one to one hundred in order.",
                           "temperature": 0, "seed": 123, "n_predict": 24, "ignore_eos": True,
                           "cache_prompt": False, "stream": False}).encode()
        proc = subprocess.Popen(trial, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
        try:
            deadline = time.monotonic() + 180
            while proc.poll() is None:
                try:
                    with opener.open(url + "/health", timeout=2) as response:
                        if json.load(response).get("status") == "ok":
                            break
                except (OSError, ValueError):
                    pass
                if time.monotonic() >= deadline:
                    raise TimeoutError("startup timed out")
                time.sleep(0.5)
            if proc.poll() is not None:
                raise RuntimeError(f"engine exit {proc.returncode}")
            samples = []
            for _ in range(3):
                req = urllib.request.Request(url + "/completion", data=body,
                                             headers={"Content-Type": "application/json"})
                with opener.open(req, timeout=120) as response:
                    timings = json.load(response)["timings"]
                if timings["predicted_n"] != 24 or timings["predicted_per_second"] <= 0:
                    raise ValueError("incomplete sample")
                samples.append(timings["predicted_per_second"])
            scores[mib] = statistics.median(samples[1:])
            print(f"[Cache test] {mib} MiB: {scores[mib]:.2f} tokens/s", flush=True)
        except (OSError, RuntimeError, ValueError, KeyError) as exc:
            print(f"[Cache test] {mib} MiB: {exc}", flush=True)
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait()
    if not scores:
        print(f"[Cache test] No usable timings. Starting with the planned {planned} MiB.", flush=True)
        return command
    winner = max(scores, key=scores.get)
    selected = list(command)
    selected[cache_index] = str(winner)
    print(f"[Cache test] Using {winner} MiB for this launch", flush=True)
    return selected


def lower_memory_plan(command):
    """Return a single conservative startup retry, preserving slot count."""
    args = list(command)
    slots = int(args[args.index("-np") + 1])
    pos = args.index("-c") + 1
    per_slot = int(args[pos]) // slots
    if per_slot >= 1024:
        args[pos] = str(slots * (per_slot // 512 * 256))
    if "--moe-cache-mib" in args:
        i = args.index("--moe-cache-mib") + 1
        args[i] = str(max(128, int(args[i]) // 512 * 256))
    elif "-ncmoe" in args:
        i = args.index("-ncmoe") + 1
        args[i - 1:i + 1] = ["-cmoe"]
    elif "-ngl" in args:
        i = args.index("-ngl") + 1
        layers = int(args[i])
        args[i] = str(0 if layers == 99 else max(0, layers // 2))
    return args


def spawn_engine(command, report=None):
    """Tee native diagnostics and report the allocation from this child only."""
    if "--log-file" not in command or "-np" not in command:
        return subprocess.Popen(command)
    from gpu_handoff import prepare, watch_idle_key
    command, env = prepare(command)
    if (report is None or not report.get("retry")) and os.environ.get("QIDONG_COMPARE_CACHE") == "1" and "--moe-cache-mib" in command:
        trial_env = env.copy()
        trial_env.pop("QIDONG_EXPERT_PROFILE", None)
        trial_env.pop("QIDONG_IDLE_EVENT", None)
        command = compare_cache(command, trial_env)
    if report is not None:
        report["command"] = command
    proc = subprocess.Popen(command, stderr=subprocess.PIPE, env=env)
    watch_idle_key(proc, env.get("QIDONG_IDLE_EVENT"))
    slots = int(command[command.index("-np") + 1])
    expected = int(command[command.index("-c") + 1]) // slots

    def relay():
        import sys
        with proc.stderr as pipe:
            for line in iter(pipe.readline, b""):
                sys.stderr.buffer.write(line)
                sys.stderr.buffer.flush()
                plain = re.sub(rb"\x1b\[[0-9;]*m", b"", line)
                if report is not None:
                    lower = plain.lower()
                    if b"model loaded" in lower or b"listening on http" in lower:
                        report["ready"] = True
                    if any(word in lower for word in (b"out of memory", b"cudamalloc failed",
                                                      b"failed to allocate", b"cannot allocate memory")):
                        report["oom"] = True
                    if b"unknown pre-tokenizer" in lower or b"unknown model architecture" in lower:
                        report["incompatible"] = True
                m = re.search(rb"n_slots\s*=\s*(\d+).*?n_ctx_slot\s*=\s*(\d+)", plain)
                if m:
                    actual = tuple(map(int, m.groups()))
                    print(f"[Engine] {actual[0]} slot(s), {actual[1]} tokens/slot (planned {slots} x {expected})", flush=True)
                elif b"unknown pre-tokenizer" in plain or b"unknown model architecture" in plain:
                    print("[Engine] GGUF architecture/tokenizer unsupported by this engine build.", flush=True)
    reader = threading.Thread(target=relay)
    if report is not None:
        report["reader"] = reader
    reader.start()
    return proc
