# -*- coding: utf-8 -*-
import os
import sys
import json
import struct
import ctypes
import re


def _detect_console_encoding() -> str:
    try:
        cp = ctypes.windll.kernel32.GetConsoleOutputCP()
        if cp == 65001:
            return "utf-8"
        if cp in (936, 54936):
            return "gbk"
        if cp > 0:
            return f"cp{cp}"
    except Exception:
        pass
    try:
        acp = ctypes.windll.kernel32.GetACP()
        if acp in (936, 54936):
            return "gbk"
        if acp > 0:
            return f"cp{acp}"
    except Exception:
        pass
    return "utf-8"


_CONSOLE_ENC = _detect_console_encoding()


def _bat_write(text: str) -> None:
    """Write text to Windows console matching active console codepage."""
    try:
        kernel32 = ctypes.windll.kernel32
        h_stdout = kernel32.GetStdHandle(-11)
        written = ctypes.c_ulong(0)
        if kernel32.WriteConsoleW(h_stdout, text, len(text), ctypes.byref(written), None):
            return
    except Exception:
        pass
    try:
        sys.stdout.buffer.write(text.encode(_CONSOLE_ENC, errors="replace"))
        sys.stdout.buffer.flush()
    except Exception:
        try:
            sys.stdout.write(text)
            sys.stdout.flush()
        except Exception:
            pass


TARGET_DIR = os.path.dirname(os.path.abspath(__file__))
if TARGET_DIR not in sys.path:
    sys.path.insert(0, TARGET_DIR)
MODELS_DIR = os.path.join(TARGET_DIR, "models")
CACHE_FILE = os.path.join(TARGET_DIR, ".models_cache.json")
CONFIG_DIRS_FILE = os.path.join(TARGET_DIR, "model_dirs.txt")


def get_system_ram_info():
    """Return physical RAM info (total, used, available) in GB."""
    try:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
        total_ram = round(stat.ullTotalPhys / (1024**3), 1)
        avail_ram = round(stat.ullAvailPhys / (1024**3), 1)
        used_ram = round(total_ram - avail_ram, 1)
        return total_ram, used_ram, avail_ram
    except Exception:
        return 32.0, 12.0, 20.0


def get_system_ram_gb():
    total_ram, _, _ = get_system_ram_info()
    return total_ram


VIRTUAL_GPU_KEYWORDS = (
    "microsoft basic", "remote", "virtual", "vmware", "hyper-v",
    "parsec", "oray", "sunlogin", "spacedesk", "gameviewer", "idd",
)
SPLIT_GGUF_RE = re.compile(r"^(?P<base>.+)-(?P<part>\d{5})-of-(?P<total>\d{5})\.gguf$", re.IGNORECASE)
VISION_MODEL_HINTS = (
    "vl", "vision", "llava", "pixtral", "minicpm-v", "minicpmv", "internvl",
    "gemma-3", "gemma3", "molmo", "idefics", "smolvlm", "glm-4v", "cogvlm",
    "janus", "ovis", "omni", "multimodal",
)
GENERIC_NAME_TOKENS = {
    "gguf", "mmproj", "f16", "fp16", "bf16", "f32", "q2", "q3", "q4", "q5",
    "q6", "q8", "k", "m", "s", "l", "xs", "xxs", "iq1", "iq2", "iq3", "iq4",
    "instruct", "chat", "it", "base", "model", "v1", "v2", "00001", "of",
}


def _detect_windows_gpu_vram():
    """Detect real AMD/Intel GPU VRAM via Windows Display Adapter registry; returns 0 GB for CPU-only."""
    try:
        import winreg
    except Exception:
        return "CPU Only", 0.0, 0.0, 0.0

    base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    best_name, best_gb = None, 0.0
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as root:
            idx = 0
            while True:
                try:
                    sub = winreg.EnumKey(root, idx)
                    idx += 1
                except OSError:
                    break
                if not sub.isdigit():
                    continue
                try:
                    with winreg.OpenKey(root, sub) as sk:
                        desc = ""
                        try:
                            desc, _ = winreg.QueryValueEx(sk, "DriverDesc")
                        except OSError:
                            pass
                        desc_s = str(desc or "").strip()
                        if any(k in desc_s.lower() for k in VIRTUAL_GPU_KEYWORDS):
                            continue
                        mem_bytes = 0
                        for kname in ("HardwareInformation.qwMemorySize", "HardwareInformation.MemorySize"):
                            try:
                                val, _ = winreg.QueryValueEx(sk, kname)
                                if isinstance(val, bytes):
                                    val = int.from_bytes(val, "little", signed=False)
                                elif isinstance(val, int) and val < 0:
                                    val = val & 0xFFFFFFFF
                                if val and val > 0:
                                    mem_bytes = int(val)
                                    break
                            except OSError:
                                pass
                        gb = round(mem_bytes / (1024**3), 1)
                        if gb > best_gb:
                            best_gb = gb
                            best_name = desc_s or "GPU"
                except OSError:
                    continue
    except Exception:
        pass

    if best_name and best_gb >= 1.0:
        used_gb = round(min(1.2, best_gb * 0.15), 1)
        free_gb = round(max(0.5, best_gb - used_gb), 1)
        return best_name, best_gb, used_gb, free_gb
    return "CPU Only (No Dedicated GPU)", 0.0, 0.0, 0.0


def get_system_vram_info():
    """Return GPU name, total VRAM, used VRAM, free VRAM (GB) for NVIDIA/AMD/Intel/CPU."""
    import subprocess
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.used,memory.free", "--format=csv,noheader,nounits"],
            encoding="utf-8",
            errors="ignore",
            timeout=2,
            creationflags=0x08000000 if sys.platform == "win32" else 0,
        )
        line = out.strip().split("\n")[0]
        parts = [x.strip() for x in line.split(",")]
        gpu_name = parts[0]
        total_gb = round(int(parts[1]) / 1024.0, 1)
        used_gb = round(int(parts[2]) / 1024.0, 1)
        free_gb = round(int(parts[3]) / 1024.0, 1)
        return gpu_name, total_gb, used_gb, free_gb
    except Exception:
        return _detect_windows_gpu_vram()


def get_gguf_total_size_info(filepath):
    """Return (total_bytes, found_parts, expected_parts, is_split, is_complete) for single or split GGUFs."""
    fname = os.path.basename(filepath)
    parent = os.path.dirname(os.path.abspath(filepath))
    m = SPLIT_GGUF_RE.match(fname)
    if not m:
        try:
            return os.path.getsize(filepath), 1, 1, False, True
        except Exception:
            return 0, 1, 1, False, False

    base = m.group("base").lower()
    expected = int(m.group("total"))
    total_bytes = 0
    found = 0
    try:
        for entry in os.scandir(parent):
            if not entry.is_file():
                continue
            om = SPLIT_GGUF_RE.match(entry.name)
            if om and om.group("base").lower() == base and int(om.group("total")) == expected:
                found += 1
                total_bytes += entry.stat().st_size
    except Exception:
        try:
            total_bytes = os.path.getsize(filepath)
            found = 1
        except Exception:
            pass
    return total_bytes, found, expected, True, (found >= expected)


def _tokenize_model_name(name):
    stem = os.path.splitext(os.path.basename(name))[0].lower()
    stem = re.sub(r"-\d{5}-of-\d{5}$", "", stem)
    raw = re.split(r"[^a-z0-9.]+", stem)
    return {t for t in raw if len(t) >= 2 and t not in GENERIC_NAME_TOKENS}


def find_matching_mmproj(filepath):
    """Find best matching *mmproj*.gguf for a model without falsely pairing text-only models."""
    model_abs = os.path.abspath(filepath)
    model_dir = os.path.dirname(model_abs)
    model_name = os.path.basename(model_abs).lower()
    model_tokens = _tokenize_model_name(model_name)
    is_vision_model = any(h in model_name for h in VISION_MODEL_HINTS)

    candidates = []
    seen = set()
    for search_dir, same_dir in ((model_dir, True), (MODELS_DIR, False)):
        if not search_dir or not os.path.isdir(search_dir):
            continue
        try:
            for entry in os.scandir(search_dir):
                if entry.is_file() and entry.name.lower().endswith(".gguf") and "mmproj" in entry.name.lower():
                    p = os.path.abspath(entry.path)
                    k = os.path.normcase(p)
                    if k not in seen:
                        seen.add(k)
                        candidates.append((p, entry.name, same_dir))
        except Exception:
            continue

    if not candidates:
        return ""

    best_path = ""
    best_score = 0
    for cand_path, cand_name, same_dir in candidates:
        cand_tokens = _tokenize_model_name(cand_name)
        overlap = model_tokens & cand_tokens
        score = len(overlap) * 10 + (3 if same_dir else 0)
        # Require strong token overlap (or >=1 shared family token for explicit vision models)
        if len(overlap) >= 2 or (is_vision_model and len(overlap) >= 1):
            if score > best_score:
                best_score = score
                best_path = cand_path
        elif is_vision_model and same_dir and len(candidates) == 1 and not cand_tokens:
            # Generic `mmproj-model-f16.gguf` sitting alone next to an explicit VL/vision model
            if 2 > best_score:
                best_score = 2
                best_path = cand_path

    return best_path


def get_system_vram_gb():
    _, total_gb, _, _ = get_system_vram_info()
    return total_gb


NON_LLM_ARCHS = {
    "qwen_image21", "flux", "sd1", "sdxl", "sd3", "wan", "hunyuan", "aura",
    "cogvideox", "mochi", "ltx-video", "cosmos",
}


def read_gguf_blocks_and_arch(filepath):
    """Fast-parse GGUF header metadata for block_count and general.architecture."""
    blocks = 40
    arch = "unknown"
    try:
        with open(filepath, "rb") as f:
            magic = f.read(4)
            if magic != b"GGUF":
                return 40, "unknown"
            version = struct.unpack("<I", f.read(4))[0]
            if version >= 2:
                tensor_count = struct.unpack("<Q", f.read(8))[0]
                kv_count = struct.unpack("<Q", f.read(8))[0]
            else:
                tensor_count = struct.unpack("<I", f.read(4))[0]
                kv_count = struct.unpack("<I", f.read(4))[0]

            def read_str():
                if version >= 2:
                    l = struct.unpack("<Q", f.read(8))[0]
                else:
                    l = struct.unpack("<I", f.read(4))[0]
                return f.read(l).decode("utf-8", errors="ignore")

            def read_val(vtype):
                if vtype == 0: return struct.unpack("<B", f.read(1))[0]
                elif vtype == 1: return struct.unpack("<b", f.read(1))[0]
                elif vtype == 2: return struct.unpack("<H", f.read(2))[0]
                elif vtype == 3: return struct.unpack("<h", f.read(2))[0]
                elif vtype == 4: return struct.unpack("<I", f.read(4))[0]
                elif vtype == 5: return struct.unpack("<i", f.read(4))[0]
                elif vtype == 6: return struct.unpack("<f", f.read(4))[0]
                elif vtype == 7: return struct.unpack("<?", f.read(1))[0]
                elif vtype == 8: return read_str()
                elif vtype == 9:
                    if version >= 2:
                        arr_type, arr_len = struct.unpack("<IQ", f.read(12))
                    else:
                        arr_type, arr_len = struct.unpack("<II", f.read(8))
                    if arr_type == 8:
                        for _ in range(arr_len):
                            read_str()
                    else:
                        sizes = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
                        f.seek(arr_len * sizes.get(arr_type, 0), 1)
                    return None
                elif vtype == 10: return struct.unpack("<Q", f.read(8))[0]
                elif vtype == 11: return struct.unpack("<q", f.read(8))[0]
                elif vtype == 12: return struct.unpack("<d", f.read(8))[0]
                return None

            for _ in range(min(kv_count, 500)):
                k = read_str()
                vtype = struct.unpack("<I", f.read(4))[0]
                val = read_val(vtype)
                if k == "general.architecture" and isinstance(val, str):
                    arch = val.lower()
                if k.endswith(".block_count") and isinstance(val, int) and val > 0:
                    blocks = val
                    if arch != "unknown":
                        break
    except Exception:
        pass
    return blocks, arch


def read_gguf_blocks(filepath):
    blocks, _ = read_gguf_blocks_and_arch(filepath)
    return blocks


def get_configured_model_dirs():
    """
    Return all configured model scan directories:
    1. Local `models` folder in the application root
    2. Custom external folders configured in `model_dirs.txt`
    """
    dirs = []
    local_dir = os.path.join(TARGET_DIR, "models")
    if os.path.exists(local_dir):
        dirs.append({"path": os.path.abspath(local_dir), "tag": "[Local]"})

    if os.path.exists(CONFIG_DIRS_FILE):
        try:
            with open(CONFIG_DIRS_FILE, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    clean_path = os.path.abspath(line)
                    if os.path.exists(clean_path):
                        drive = os.path.splitdrive(clean_path)[0]
                        tag = f"[Drive {drive.rstrip(':')}]" if drive else f"[{os.path.basename(clean_path)}]"
                        dirs.append({"path": clean_path, "tag": tag})
        except Exception:
            pass

    seen = set()
    unique_dirs = []
    for d in dirs:
        norm = os.path.normcase(os.path.normpath(d["path"]))
        if norm not in seen:
            seen.add(norm)
            unique_dirs.append(d)

    return unique_dirs


def scan_models():
    """Scan all configured directories for GGUF model metadata and defaults."""
    configured_dirs = get_configured_model_dirs()
    if not configured_dirs:
        return []

    total_ram = get_system_ram_gb()
    total_vram = get_system_vram_gb()

    cache = {}
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                cache = json.load(f)
        except Exception:
            cache = {}

    cache_dirty = False
    models = []
    seen_paths = set()

    for dir_info in configured_dirs:
        dir_path = dir_info["path"]
        tag = dir_info["tag"]

        def _iter_gguf_entries(root_dir):
            try:
                for e in os.scandir(root_dir):
                    if e.is_file() and e.name.lower().endswith(".gguf") and "mmproj" not in e.name.lower():
                        yield e
                    elif e.is_dir() and not e.name.startswith("."):
                        try:
                            for sub in os.scandir(e.path):
                                if sub.is_file() and sub.name.lower().endswith(".gguf") and "mmproj" not in sub.name.lower():
                                    yield sub
                        except Exception:
                            pass
            except Exception:
                pass

        try:
            for entry in _iter_gguf_entries(dir_path):
                split_m = SPLIT_GGUF_RE.match(entry.name)
                if split_m and int(split_m.group("part")) > 1:
                    continue
                full_path = os.path.abspath(entry.path)
                norm_full = os.path.normcase(full_path)
                if norm_full in seen_paths:
                    continue
                seen_paths.add(norm_full)

                stat = entry.stat()
                total_bytes, found_parts, expected_parts, is_split, is_complete = get_gguf_total_size_info(full_path)
                size_gb = round(total_bytes / (1024**3), 2)
                mtime = stat.st_mtime

                cached = cache.get(full_path) or cache.get(entry.name)
                if cached and cached.get("mtime") == mtime and "blocks" in cached and "arch" in cached:
                    blocks = cached["blocks"]
                    arch = cached.get("arch", "unknown")
                else:
                    blocks, arch = read_gguf_blocks_and_arch(full_path)
                    cache[full_path] = {"mtime": mtime, "blocks": blocks, "size_gb": size_gb, "arch": arch}
                    cache_dirty = True

                is_unsupported = arch in NON_LLM_ARCHS
                is_oversized = (total_vram > 0.5) and (size_gb > max(2.0, total_vram - 1.5))

                if total_vram <= 0.5:
                    high_ngl = 0
                    low_ngl = 0
                elif blocks > 0:
                    gb_per_layer = max(0.05, size_gb / blocks)
                    if is_oversized:
                        high_ngl = min(blocks - 2, max(1, int(max(0.5, total_vram - 2.0) / gb_per_layer)))
                        low_ngl = min(max(1, high_ngl - 2), max(1, int(max(0.5, min(6.0, total_vram * 0.6) - 1.0) / gb_per_layer)))
                    else:
                        high_ngl = blocks
                        low_ngl = min(blocks - 2, max(1, int(max(0.5, min(8.0, total_vram * 0.75) - 1.2) / gb_per_layer)))
                else:
                    high_ngl = 28
                    low_ngl = 12

                avail_kv_gb = max(1.0, total_ram - 2.0 - size_gb)
                gb_per_token = (max(20, blocks) * 8704) / (1024**3)
                raw_tokens = int(avail_kv_gb / gb_per_token)

                if raw_tokens >= 131072: pure_ram_ctx, pure_ram_ctx_label = 131072, "128K"
                elif raw_tokens >= 98304: pure_ram_ctx, pure_ram_ctx_label = 98304, "96K"
                elif raw_tokens >= 65536: pure_ram_ctx, pure_ram_ctx_label = 65536, "64K"
                elif raw_tokens >= 49152: pure_ram_ctx, pure_ram_ctx_label = 49152, "48K"
                elif raw_tokens >= 32768: pure_ram_ctx, pure_ram_ctx_label = 32768, "32K"
                elif raw_tokens >= 16384: pure_ram_ctx, pure_ram_ctx_label = 16384, "16K"
                else: pure_ram_ctx, pure_ram_ctx_label = 8192, "8K"

                split_tag = ""
                if is_split:
                    split_tag = f" [{expected_parts}-Part Split]" if is_complete else f" [INCOMPLETE Split {found_parts}/{expected_parts}]"
                display_title = f"{tag} {entry.name}{split_tag}"

                models.append({
                    "filename": entry.name,
                    "display_title": display_title,
                    "source_tag": tag,
                    "path": full_path,
                    "size_gb": size_gb,
                    "arch": arch,
                    "is_unsupported": is_unsupported,
                    "is_oversized": 1 if is_oversized else 0,
                    "block_count": blocks,
                    "high_ngl": high_ngl,
                    "low_ngl": low_ngl,
                    "remain_high": max(0, blocks - high_ngl),
                    "remain_low": max(0, blocks - low_ngl),
                    "pure_ram_ctx": pure_ram_ctx,
                    "pure_ram_ctx_label": pure_ram_ctx_label,
                    "remain_ram": 2.0,
                })
        except Exception:
            continue

    if cache_dirty:
        try:
            with open(CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(cache, f, ensure_ascii=False)
        except Exception:
            pass

    models.sort(key=lambda x: (0 if x["source_tag"] == "[Local]" else 1, x["filename"].lower()))
    return models


def list_models_for_bat():
    models = scan_models()
    for idx, m in enumerate(models, 1):
        size_display = f"{m['size_gb']:.2f} GB"
        if m.get("is_unsupported"):
            size_display += f" [ImageGen:{m['arch']}, unsupported by llama.cpp]"
        # Pipe "|" delimiter prevents Windows drive colons (C:, D:, I:) from splitting fields
        line = (
            f"{idx}|{m['path']}|{m['display_title']}|{size_display}|{m['is_oversized']}|"
            f"{m['high_ngl']}|{m['low_ngl']}|{m['block_count']}|{m['remain_high']}|"
            f"{m['remain_low']}|{m['pure_ram_ctx']}|{m['pure_ram_ctx_label']}|{m['remain_ram']:.1f}\n"
        )
        _bat_write(line)


def calc_strategy(filepath, choice, is_oversized, target_vram=None, opt_choice="1"):
    total_ram, used_ram, avail_ram = get_system_ram_info()
    gpu_name, total_vram, used_vram, free_vram = get_system_vram_info()

    try:
        total_bytes, _, _, _, _ = get_gguf_total_size_info(filepath)
        size_gb = round(total_bytes / (1024**3), 2) if total_bytes > 0 else 5.0
    except Exception as e:
        print(f"[WARNING] calc_strategy: cannot read model size ({filepath}): {e}", file=sys.stderr)
        size_gb = 5.0

    blocks, arch = read_gguf_blocks_and_arch(filepath)
    if blocks <= 0:
        blocks = 40
    gb_per_layer = max(0.05, size_gb / blocks)
    fname_low = os.path.basename(filepath).lower()
    is_giant_moe_ple = (arch in ("qwen4exp", "qwen3next")) or (
        size_gb >= 40.0 and ("flash-next" in fname_low or "qwen3.8" in fname_low)
    )

    opt = str(opt_choice).strip() if opt_choice else "1"

    # Dynamically budget VRAM & RAM based on the selected optimization tier
    if opt == "1":
        gpu_total_budget = round(max(0.5, min(total_vram - 0.8, free_vram + 0.6)), 1) if total_vram > 0.5 else 0.0
        avail_ram_budget = round(min(total_ram - 2.5, max(4.0, avail_ram)), 1)
        opt_label = "Fast Cleanup"
    elif opt == "2":
        gpu_total_budget = round(max(0.5, min(total_vram - 0.6, free_vram + 1.0)), 1) if total_vram > 0.5 else 0.0
        avail_ram_budget = round(min(total_ram - 2.0, max(4.0, avail_ram + 1.5)), 1)
        opt_label = "Extreme Cleanup"
    elif opt == "3":
        gpu_total_budget = round(max(0.5, total_vram - 1.6), 1) if total_vram > 0.5 else 0.0
        avail_ram_budget = round(min(total_ram - 3.0, max(4.0, avail_ram)), 1)
        opt_label = "RAM Trim Only"
    else:  # opt == "4"
        gpu_total_budget = round(max(0.5, total_vram - max(1.5, used_vram)), 1) if total_vram > 0.5 else 0.0
        avail_ram_budget = round(max(3.0, avail_ram - 3.0), 1)
        opt_label = "As-Is (Unoptimized)"

    # Dedicated scheduling for giant MoE+PLE architectures (e.g., qwen4exp / qwen3next)
    if is_giant_moe_ple:
        sampling = "--temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0"
        is_swift = "swift" in fname_low
        base_nonexp_vram = 4.9 if is_swift else 5.2
        max_moe_cache = 3584 if is_swift else 3072
        if total_vram <= 0.5 or str(choice) == "5":
            ngl = 0
            ctx = 16384
            applied_vram = 0.0
            model_vram_est = 0.0
            remain_layers = blocks
            flags = f"-lm mmap -lzm on -ctk q8_0 -ctv q8_0 {sampling}"
            mode = f"MoE+PLE Pure RAM ({ctx} ctx - SSD mmap - {opt_label})"
        elif str(choice) == "1":
            ngl = 99
            moe_cache = min(max_moe_cache, max(1024, int(max(1.0, gpu_total_budget - (5.6 if is_swift else 6.0)) * 1024)))
            if total_vram >= 11.9 and "flash-next" in fname_low and "ud-iq1_s" in fname_low:
                extra_cache = max(0, int((free_vram - 10.0) * 1024))
                moe_cache = min(4096, moe_cache + extra_cache)
                if os.environ.get("QIDONG_EXPERT_MIB") == "4096":
                    moe_cache = 4096
            ctx = 32768 if gpu_total_budget >= 8.5 else 16384
            model_vram_est = round(min(total_vram, base_nonexp_vram + moe_cache / 1024.0), 1)
            applied_vram = round(min(total_vram, model_vram_est + 1.0), 1)
            remain_layers = 0
            flags = f"-cmoe --moe-cache-mib {moe_cache} -lm mmap -lzm on -ctk q8_0 -ctv q8_0 {sampling}"
            mode = f"MoE+PLE Hybrid ({ctx} ctx - {moe_cache}M MoE Cache - SSD mmap - {opt_label})"
        elif str(choice) == "2":
            ngl = 99
            moe_cache = min(max_moe_cache, max(1024, int(max(1.0, gpu_total_budget - (5.2 if is_swift else 5.5)) * 1024)))
            ctx = 49152 if avail_ram_budget >= 18.0 else 32768
            model_vram_est = round(min(total_vram, base_nonexp_vram + moe_cache / 1024.0), 1)
            applied_vram = round(min(total_vram, model_vram_est + 0.5), 1)
            remain_layers = 0
            flags = f"-cmoe --moe-cache-mib {moe_cache} -lm mmap -lzm on -nkvo -ctk q8_0 -ctv q8_0 {sampling}"
            mode = f"MoE+PLE Long Context ({ctx} ctx - KV in RAM - SSD mmap - {opt_label})"
        elif str(choice) == "3":
            ngl = 99
            moe_cache = 1024
            ctx = 16384
            model_vram_est = 6.0
            applied_vram = 6.5
            remain_layers = 0
            flags = f"-cmoe --moe-cache-mib {moe_cache} -lm mmap -lzm on -nkvo -ctk q4_0 -ctv q4_0 {sampling}"
            mode = f"MoE+PLE Balanced ({ctx} ctx - ~5G VRAM Reserved - SSD mmap - {opt_label})"
        elif str(choice) == "4":
            target_str = str(target_vram).strip().lower() if target_vram else "6.0"
            m_num = re.search(r"(\d+(?:\.\d+)?)", target_str)
            target = float(m_num.group(1)) if m_num else 6.0
            max_safe = round(max(2.0, gpu_total_budget - 0.2), 1)
            applied_vram = round(min(max(2.0, target), max_safe), 1)
            if applied_vram < 4.5:
                ngl = 0
                model_vram_est = 0.0
                remain_layers = blocks
                flags = f"-lm mmap -lzm on -nkvo -ctk q8_0 -ctv q8_0 {sampling}"
                mode = f"MoE+PLE Low VRAM Fallback RAM ({applied_vram}G Cap - SSD mmap - {opt_label})"
            else:
                ngl = 99
                moe_cache = max(0, int((applied_vram - 4.5) * 1024))
                model_vram_est = applied_vram
                remain_layers = 0
                cache_flag = f"--moe-cache-mib {moe_cache} " if moe_cache >= 256 else ""
                flags = f"-cmoe {cache_flag}-lm mmap -lzm on -nkvo -ctk q8_0 -ctv q8_0 {sampling}"
                mode = f"MoE+PLE Custom VRAM ({applied_vram}G Cap - {moe_cache}M Cache - SSD mmap - {opt_label})"
            ctx = 16384
        else:
            ngl = 99
            ctx = 32768
            model_vram_est = 8.2
            applied_vram = 9.2
            remain_layers = 0
            flags = f"-cmoe --moe-cache-mib 3072 -lm mmap -lzm on -ctk q8_0 -ctv q8_0 {sampling}"
            mode = f"MoE+PLE Default Hybrid ({ctx} ctx - SSD mmap - {opt_label})"
        res = f"{ngl}:{ctx}:{mode}:{flags}:{remain_layers}:{model_vram_est:.1f}:{applied_vram:.1f}:{blocks}\n"
        _bat_write(res)
        return

    # Force safe CPU/RAM strategy whenever no dedicated GPU VRAM is detected
    if total_vram <= 0.5:
        ngl = 0
        applied_vram = 0.0
        model_vram_est = 0.0
        remain_layers = blocks
        avail_kv_gb = max(1.0, avail_ram_budget - size_gb)
        gb_per_token = (max(20, blocks) * 8704) / (1024**3)
        raw_tokens = int(avail_kv_gb / gb_per_token)
        if raw_tokens >= 65536: ctx = 65536
        elif raw_tokens >= 32768: ctx = 32768
        elif raw_tokens >= 16384: ctx = 16384
        else: ctx = max(4096, (raw_tokens // 2048) * 2048)
        flags = "-ctk q8_0 -ctv q8_0"
        mode = f"CPU-Only Pure RAM Mode ({ctx} ctx - No Dedicated GPU - {opt_label})"
        res = f"{ngl}:{ctx}:{mode}:{flags}:{remain_layers}:{model_vram_est:.1f}:{applied_vram:.1f}:{blocks}\n"
        _bat_write(res)
        return

    if str(choice) == "1":  # Full VRAM / Max GPU Acceleration
        if str(is_oversized) != "1" and size_gb <= gpu_total_budget - 1.2:
            ngl = 99
            model_vram_est = size_gb
            remain_layers = 0
            applied_vram = round(min(total_vram, size_gb + 1.5), 1)
            avail_kv_gb = max(0.8, gpu_total_budget - model_vram_est)
            gb_per_token = (max(20, blocks) * 8704) / (1024**3)
            raw_tokens = int(avail_kv_gb / gb_per_token)
            if raw_tokens >= 131072: ctx = 131072
            elif raw_tokens >= 65536: ctx = 65536
            elif raw_tokens >= 49152: ctx = 49152
            elif raw_tokens >= 32768: ctx = 32768
            elif raw_tokens >= 24576: ctx = 24576
            elif raw_tokens >= 16384: ctx = 16384
            elif raw_tokens >= 12288: ctx = 12288
            else: ctx = max(8192, (raw_tokens // 2048) * 2048)
            flags = "-ctk q8_0 -ctv q8_0"
            mode = f"Full VRAM Turbo (All GPU - {ctx} ctx - {opt_label})"
        else:
            weights_budget = round(max(2.0, gpu_total_budget - 1.8), 1)
            ngl = min(blocks - 2, max(4, int(weights_budget / gb_per_layer)))
            model_vram_est = round(ngl * gb_per_layer, 1)
            remain_layers = blocks - ngl
            applied_vram = total_vram
            avail_kv_gb = max(0.8, gpu_total_budget - model_vram_est)
            gb_per_token = (max(20, blocks) * 8704) / (1024**3)
            raw_tokens = int(avail_kv_gb / gb_per_token)
            if raw_tokens >= 16384: ctx = 16384
            elif raw_tokens >= 12288: ctx = 12288
            else: ctx = 8192
            flags = "-ctk q8_0 -ctv q8_0"
            mode = f"Max GPU Offload ({ctx} ctx - {ngl}/{blocks} layers GPU - {opt_label})"

    elif str(choice) == "2":  # VRAM Weights + System RAM KV Context
        weights_budget = round(max(3.0, gpu_total_budget - 0.3), 2)
        if size_gb <= weights_budget:
            ngl = 99
            model_vram_est = size_gb
            remain_layers = 0
            applied_vram = round(min(total_vram, size_gb + 0.3), 1)
            model_ram = 0.0
        else:
            ngl = min(blocks - 1, max(4, int(weights_budget / gb_per_layer)))
            model_vram_est = round(ngl * gb_per_layer, 1)
            remain_layers = blocks - ngl
            applied_vram = round(min(total_vram, model_vram_est + 0.3), 1)
            model_ram = max(0.0, size_gb - model_vram_est)

        avail_kv_ram = max(1.0, avail_ram_budget - model_ram)
        gb_per_token = (max(20, blocks) * 8704) / (1024**3)
        raw_tokens = int(avail_kv_ram / gb_per_token)
        if raw_tokens >= 131072: ctx = 131072
        elif raw_tokens >= 98304: ctx = 98304
        elif raw_tokens >= 65536: ctx = 65536
        elif raw_tokens >= 49152: ctx = 49152
        elif raw_tokens >= 32768: ctx = 32768
        elif raw_tokens >= 24576: ctx = 24576
        elif raw_tokens >= 16384: ctx = 16384
        else: ctx = max(8192, (raw_tokens // 4096) * 4096)
        flags = "-nkvo -ctk q8_0 -ctv q8_0"

        if ngl == 99 or ngl >= blocks:
            mode = f"VRAM Model + RAM Context ({ctx} ctx - All GPU - KV in RAM - {opt_label})"
        else:
            mode = f"VRAM Model + RAM Context ({ctx} ctx - {ngl}/{blocks} GPU - KV in RAM - {opt_label})"

    elif str(choice) == "3":  # Balanced Coexistence
        reserved_free = min(4.0 if opt in ("1", "2") else 5.0, round(total_vram * 0.4, 1))
        applied_vram = round(max(1.5, total_vram - reserved_free), 1)
        target_weights_vram = max(0.8, applied_vram - 0.8)
        ngl = min(blocks, max(1, int(target_weights_vram / gb_per_layer)))
        if str(is_oversized) != "1" and ngl >= blocks:
            ngl = 99
            model_vram_est = size_gb
            remain_layers = 0
            model_ram = 0.0
        else:
            model_vram_est = round(min(size_gb, ngl * gb_per_layer), 1)
            remain_layers = max(0, blocks - ngl)
            model_ram = max(0.0, size_gb - model_vram_est)

        avail_kv_ram = max(1.0, avail_ram_budget - model_ram)
        gb_per_token = (max(20, blocks) * 4608) / (1024**3)
        raw_tokens = int(avail_kv_ram / gb_per_token)
        if raw_tokens >= 65536: ctx = 65536
        elif raw_tokens >= 49152: ctx = 49152
        elif raw_tokens >= 32768: ctx = 32768
        elif raw_tokens >= 24576: ctx = 24576
        elif raw_tokens >= 16384: ctx = 16384
        elif raw_tokens >= 12288: ctx = 12288
        else: ctx = max(8192, (raw_tokens // 2048) * 2048)
        flags = "-nkvo -ctk q4_0 -ctv q4_0"
        if str(is_oversized) != "1":
            mode = f"Balanced Mode ({ctx} ctx - {reserved_free}G VRAM Reserved - {opt_label})"
        else:
            mode = f"Balanced Hybrid ({ctx} ctx - {ngl}/{blocks} GPU - {reserved_free}G Reserved - {opt_label})"

    elif str(choice) == "4":  # Custom VRAM Budget
        target_str = str(target_vram).strip().lower() if target_vram else "4.0"
        num_match = re.search(r"(\d+(?:\.\d+)?)", target_str)
        if num_match:
            try:
                target = float(num_match.group(1))
            except Exception:
                target = 4.0
        else:
            target = 4.0

        if target <= 0.0:
            target = 4.0

        max_safe_budget = round(max(2.0, gpu_total_budget - 0.2), 1)
        applied_vram = round(min(target, max_safe_budget), 1)

        target_weights = max(0.5, applied_vram - 0.3)
        if size_gb <= target_weights:
            ngl = 99
            model_vram_est = size_gb
            remain_layers = 0
            applied_vram = round(min(total_vram, size_gb + 0.3), 1)
            model_ram = 0.0
        else:
            ngl = min(blocks - 1, max(1, int(target_weights / gb_per_layer)))
            model_vram_est = round(ngl * gb_per_layer, 1)
            remain_layers = blocks - ngl
            applied_vram = round(min(total_vram, model_vram_est + 0.3), 1)
            model_ram = max(0.0, size_gb - model_vram_est)

        avail_kv_ram = max(1.0, avail_ram_budget - model_ram)
        gb_per_token = (max(20, blocks) * 8704) / (1024**3)
        raw_tokens = int(avail_kv_ram / gb_per_token)
        if raw_tokens >= 131072: ctx = 131072
        elif raw_tokens >= 98304: ctx = 98304
        elif raw_tokens >= 65536: ctx = 65536
        elif raw_tokens >= 49152: ctx = 49152
        elif raw_tokens >= 32768: ctx = 32768
        elif raw_tokens >= 24576: ctx = 24576
        elif raw_tokens >= 16384: ctx = 16384
        else: ctx = max(8192, (raw_tokens // 4096) * 4096)
        flags = "-nkvo -ctk q8_0 -ctv q8_0"

        free_gpu = round(max(0.0, total_vram - applied_vram), 1)
        if ngl == 99 or ngl >= blocks:
            mode = f"Custom VRAM ({applied_vram}G Limit - All GPU - {ctx} ctx - {free_gpu}G Free - {opt_label})"
        else:
            mode = f"Custom VRAM ({applied_vram}G Limit - {ngl}/{blocks} GPU - {ctx} ctx - {free_gpu}G Free - {opt_label})"

    elif str(choice) == "5":  # CPU / RAM Only
        ngl = 0
        applied_vram = 0.0
        model_vram_est = 0.0
        remain_layers = blocks
        avail_kv_gb = max(1.0, avail_ram_budget - size_gb)
        gb_per_token = (max(20, blocks) * 8704) / (1024**3)
        raw_tokens = int(avail_kv_gb / gb_per_token)
        if raw_tokens >= 131072: ctx = 131072
        elif raw_tokens >= 98304: ctx = 98304
        elif raw_tokens >= 65536: ctx = 65536
        elif raw_tokens >= 49152: ctx = 49152
        elif raw_tokens >= 32768: ctx = 32768
        elif raw_tokens >= 16384: ctx = 16384
        else: ctx = max(8192, (raw_tokens // 4096) * 4096)
        flags = "-ctk q8_0 -ctv q8_0"
        mode = f"CPU + RAM Only ({ctx} ctx - 0 VRAM - {opt_label})"

    else:
        ngl = 99
        ctx = 16384
        mode = f"Default Full VRAM ({opt_label})"
        flags = "-ctk q8_0 -ctv q8_0"
        remain_layers = 0
        model_vram_est = size_gb
        applied_vram = total_vram

    if ctx < 4096:
        ctx = 4096

    res = f"{ngl}:{ctx}:{mode}:{flags}:{remain_layers}:{model_vram_est:.1f}:{applied_vram:.1f}:{blocks}\n"
    _bat_write(res)


def print_resource_banner(
    filepath,
    ngl_str="99",
    ctx_str="16384",
    extra_flags="",
    mode_str="",
    role_name="Default",
    n_predict_str="3000",
    total_blocks_str="40",
):
    """Print detailed hardware/memory allocation summary and access endpoints."""
    try:
        size_bytes, _, _, _, _ = get_gguf_total_size_info(filepath)
        size_gb = round(size_bytes / (1024**3), 2) if size_bytes > 0 else 8.0
    except Exception:
        size_gb = 8.0

    filename = os.path.basename(filepath)

    try:
        total_blocks = int(total_blocks_str)
        if total_blocks <= 0:
            total_blocks = 40
    except Exception:
        total_blocks = read_gguf_blocks(filepath)

    try:
        ngl = int(ngl_str)
    except Exception:
        ngl = 99

    try:
        ctx = int(ctx_str)
    except Exception:
        ctx = 16384

    gpu_name, gpu_total, gpu_used, gpu_free = get_system_vram_info()
    ram_total, ram_used, ram_avail = get_system_ram_info()

    nkvo = "-nkvo" in extra_flags
    is_cmoe = "-cmoe" in extra_flags
    moe_cache_gb = 0.0
    if is_cmoe:
        m_cache = re.search(r"--moe-cache-mib\s+(\d+)", extra_flags)
        if m_cache:
            moe_cache_gb = round(int(m_cache.group(1)) / 1024.0, 2)

    bytes_per_tok = max(20, total_blocks) * (4608 if "q4_0" in extra_flags else 8704)
    if is_cmoe:
        kv_gb = round((ctx / 32768.0) * (0.65 if "q4_0" in extra_flags else 1.1), 2)
    else:
        kv_gb = round((ctx * bytes_per_tok) / (1024**3), 2)

    if is_cmoe and ngl > 0:
        gpu_layers = total_blocks
        cpu_layers = 0
        gpu_weights = round(5.2 + moe_cache_gb, 2)
        cpu_weights = round(max(0.0, size_gb - gpu_weights), 2)
        cuda_scratch = 0.6
        model_vram_total = round(gpu_weights + (0.0 if nkvo else kv_gb) + cuda_scratch, 1)
        model_ram_total = round(min(ram_total * 0.72, 16.0 + (kv_gb if nkvo else 0.0)), 1)
    elif ngl >= total_blocks or ngl == 99:
        gpu_layers = total_blocks
        cpu_layers = 0
        gpu_weights = size_gb
        cpu_weights = 0.0
        cuda_scratch = 0.3 if gpu_layers > 0 else 0.0
        model_vram_total = round(gpu_weights + (0.0 if nkvo else kv_gb) + cuda_scratch, 1)
        model_ram_total = round(cpu_weights + (kv_gb if nkvo else 0.0) + 0.3, 1)
    elif ngl <= 0:
        gpu_layers = 0
        cpu_layers = total_blocks
        gpu_weights = 0.0
        cpu_weights = size_gb
        cuda_scratch = 0.0
        model_vram_total = 0.0
        model_ram_total = round(
            min(ram_total * 0.75, cpu_weights + kv_gb + 0.3) if "-lm mmap" in extra_flags else (cpu_weights + kv_gb + 0.3),
            1,
        )
    else:
        gpu_layers = min(ngl, total_blocks)
        cpu_layers = max(0, total_blocks - gpu_layers)
        frac = gpu_layers / float(total_blocks)
        gpu_weights = round(size_gb * frac, 2)
        cpu_weights = round(size_gb * (1.0 - frac), 2)
        cuda_scratch = 0.3 if gpu_layers > 0 else 0.0
        model_vram_total = round(gpu_weights + (0.0 if nkvo else kv_gb) + cuda_scratch, 1)
        model_ram_total = round(cpu_weights + (kv_gb if nkvo else 0.0) + 0.3, 1)

    vram_pct = min(100, int((model_vram_total / gpu_total) * 100)) if gpu_total > 0.1 else 0
    ram_pct = min(100, int((model_ram_total / max(1.0, ram_total)) * 100))

    offload_pct = int((gpu_layers / max(1, total_blocks)) * 100)

    try:
        import network_helper
        ep = network_helper.get_all_network_endpoints()
    except Exception:
        ep = {"lan": "127.0.0.1", "tailscale": None, "easytier": None, "zerotier": None}

    kv_vram_desc = "0.00 GB (Offloaded to System RAM via -nkvo)" if nkvo else f"{kv_gb:.2f} GB (Resident in VRAM)"
    kv_ram_desc = f"{kv_gb:.2f} GB (Resident in System RAM)" if nkvo else "0.00 GB (Resident in GPU VRAM)"
    gpu_w_desc = (
        f"Non-expert layers + {moe_cache_gb:.1f} GB MoE cache in VRAM"
        if is_cmoe
        else f"{gpu_layers}/{total_blocks} layers on GPU, {offload_pct}%"
    )
    cpu_w_label = "MoE Experts   " if is_cmoe else "CPU Layers    "
    cpu_w_desc = "CPU P-cores + SSD mmap streaming (-lm mmap)" if is_cmoe else f"{cpu_layers} layers on CPU"

    lines = [
        "",
        "======================================================================",
        "               Model & Hardware Resource Allocation",
        "======================================================================",
        "[Launch Configuration]",
        f" * Model        : {filename} ({size_gb:.2f} GB)",
        f" * Strategy     : {mode_str}",
        f" * Active Role  : {role_name}",
        f" * Context Size : {ctx} Tokens  |  Max Output: {n_predict_str} Tokens",
        "",
        "[Estimated VRAM / RAM Footprint]",
        f" * Est. Model VRAM : ~{model_vram_total:.1f} GB / {gpu_total:.1f} GB ({vram_pct}%)",
        f"   - Weights       : ~{gpu_weights:.2f} GB ({gpu_w_desc})",
        f"   - KV Context    : ~{kv_vram_desc}",
        f"   - Compute Buf   : ~{cuda_scratch:.1f} GB",
        f" * Est. Model RAM  : ~{model_ram_total:.1f} GB / {ram_total:.1f} GB ({ram_pct}%)",
        f"   - {cpu_w_label}: ~{cpu_weights:.2f} GB ({cpu_w_desc})",
        f"   - KV Context    : {kv_ram_desc}",
        " * Live Hardware Status:",
        f"   - GPU           : {gpu_name} [Total {gpu_total:.1f} GB | Used {gpu_used:.1f} GB | Free {gpu_free:.1f} GB]",
        f"   - System RAM    : [Total {ram_total:.1f} GB | Used {ram_used:.1f} GB | Free {ram_avail:.1f} GB]",
        "----------------------------------------------------------------------",
    ]
    try:
        from network_helper import service_address_lines
        if os.environ.get("USE_REMOTE") == "1" and os.environ.get("CORE_READY") == "1":
            lines.extend(service_address_lines(ep))
            lines.append("   Public tunnel will launch next; URL will appear once assigned.")
        else:
            lines.extend(service_address_lines(ep))
    except Exception:
        lines.append("[Service Endpoints (Web UI & OpenAI API)]")
        lines.append(" * Local PC Web UI       : http://127.0.0.1:8080")
        lines.append(f" * LAN (Phone / Tablet)  : http://{ep['lan']}:8080")
        lines.append(" * OpenAI-Compatible API : http://127.0.0.1:8080/v1")
    lines.append("======================================================================")
    lines.append("")

    _bat_write("\n".join(lines) + "\n")


def check_template_compat(filepath):
    """Detect whether model architecture uses the Qwen ChatML Jinja template."""
    arch = "unknown"
    full_path = os.path.abspath(filepath)
    try:
        if os.path.exists(CACHE_FILE):
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                cache = json.load(f)
            cached = cache.get(full_path) or cache.get(os.path.basename(full_path))
            if cached and cached.get("arch"):
                arch = str(cached["arch"])
    except Exception:
        pass
    if arch == "unknown":
        try:
            _, arch = read_gguf_blocks_and_arch(full_path)
        except Exception:
            arch = "unknown"
    if str(arch).lower().startswith("qwen"):
        _bat_write("USE_CUSTOM\n")
    else:
        _bat_write("USE_NATIVE\n")


def main():
    if len(sys.argv) < 2 or sys.argv[1] == "--list":
        list_models_for_bat()
    elif sys.argv[1] == "--info" and len(sys.argv) >= 3:
        print(read_gguf_blocks(sys.argv[2]))
    elif sys.argv[1] == "--check-template-compat" and len(sys.argv) >= 3:
        check_template_compat(sys.argv[2])
    elif sys.argv[1] == "--find-mmproj" and len(sys.argv) >= 3:
        mm = find_matching_mmproj(sys.argv[2])
        if mm:
            _bat_write(mm + "\n")
    elif sys.argv[1] == "--vram-info":
        gn, gt, gu, gf = get_system_vram_info()
        _bat_write(f"{gn}|{gt:.1f}|{gu:.1f}|{gf:.1f}\n")
    elif sys.argv[1] == "--calc-strategy" and len(sys.argv) >= 5:
        target = sys.argv[5] if len(sys.argv) >= 6 else None
        opt = sys.argv[6] if len(sys.argv) >= 7 else "1"
        calc_strategy(sys.argv[2], sys.argv[3], sys.argv[4], target, opt)
    elif sys.argv[1] == "--print-resource-banner" and len(sys.argv) >= 3:
        filepath = sys.argv[2]
        ngl = sys.argv[3] if len(sys.argv) > 3 else "99"
        ctx = sys.argv[4] if len(sys.argv) > 4 else "16384"
        flags = sys.argv[5] if len(sys.argv) > 5 else ""
        mode = sys.argv[6] if len(sys.argv) > 6 else ""
        role = sys.argv[7] if len(sys.argv) > 7 else "Default"
        n_pred = sys.argv[8] if len(sys.argv) > 8 else "3000"
        blocks = sys.argv[9] if len(sys.argv) > 9 else "40"
        print_resource_banner(filepath, ngl, ctx, flags, mode, role, n_pred, blocks)


if __name__ == "__main__":
    main()
