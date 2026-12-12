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
from adaptive_policy import ModelProfile, META_KEYS, fit_context, kv_bytes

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
        used_gb = round(best_gb * 0.35, 1)
        free_gb = round(max(0.5, best_gb - used_gb), 1)
        return best_name + " (estimated)", best_gb, used_gb, free_gb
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


_GGML_TYPE_INFO = {
    0: (1, 4), 1: (1, 2), 2: (32, 18), 3: (32, 20),
    6: (32, 22), 7: (32, 24), 8: (32, 34), 9: (32, 36),
    10: (256, 84), 11: (256, 110), 12: (256, 144), 13: (256, 176),
    14: (256, 210), 15: (256, 292), 16: (256, 66), 17: (256, 74),
    18: (256, 98), 19: (256, 50), 20: (32, 18), 21: (256, 110),
    22: (256, 82), 23: (256, 136), 29: (256, 56), 30: (1, 2),
    34: (256, 54), 35: (256, 66), 39: (32, 17), 42: (32, 10),
}


def _write_model_cache(cache):
    import tempfile
    # Keep readers on the previous complete snapshot until the replacement is ready.
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(CACHE_FILE), prefix=".models_cache.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False)
        os.replace(tmp, CACHE_FILE)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)

def read_gguf_full_profile(filepath):
    """Parse and cache GGUF architecture, blocks, MoE expert counts, tensor sizes (GiB), and MLA flag."""
    full_path = os.path.abspath(filepath)
    parent, filename = os.path.split(full_path)
    split = SPLIT_GGUF_RE.fullmatch(filename)
    shard_paths = [full_path]
    if split:
        total = int(split["total"])
        shard_paths = [os.path.join(parent, f"{split['base']}-{i:05d}-of-{total:05d}.gguf")
                       for i in range(1, total + 1)]
    signature = []
    mtime = None
    for sp in shard_paths:
        try:
            stat = os.stat(sp)
            signature.append([stat.st_size, stat.st_mtime_ns])
            if sp == full_path:
                mtime = stat.st_mtime
        except OSError:
            signature.append(None)
    cacheable = bool(signature) and None not in signature

    cache = {}
    if mtime is not None and os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                cache = json.load(f)
            cached = cache.get(full_path)
            if (
                cached
                and cached.get("mtime") == mtime
                and not os.environ.get("QIDONG_REFRESH_PROFILE")
                and cacheable and cached.get("profile_ver") == 4
                and cached.get("shards") == signature
                and "moe_nonexp_gb" in cached
            ):
                return ModelProfile((
                    int(cached.get("blocks", 40) or 40),
                    str(cached.get("arch", "unknown")),
                    int(cached.get("expert_count", 0)),
                    float(cached.get("moe_nonexp_gb", 0.0)),
                    float(cached.get("moe_exps_gb", 0.0)),
                    int(cached.get("moe_blocks", 0)),
                    bool(cached.get("is_mla", False)),
                ), cached["metadata"])
        except Exception:
            cache = {}

    expert_count = 0
    nonexp_bytes = 0
    exp_bytes = 0
    arch = "unknown"
    blocks = 0
    is_mla = False
    moe_block_ids = set()
    metadata = {}
    raw_metadata = {}
    try:
        scalar_sz = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
        moe_archs = (
            "qwen4exp", "qwen3next", "qwen35moe", "qwen3moe",
            "glm4moe", "glm4moe_lite", "glm5-next", "deepseek2", "kimi-k2", "minimax-m2",
        )
        for sp in shard_paths:
            with open(sp, "rb") as f:
                if f.read(4) != b"GGUF":
                    cacheable = False
                    continue
                version = struct.unpack("<I", f.read(4))[0]
                if version >= 2:
                    n_tensors, n_kv = struct.unpack("<QQ", f.read(16))
                else:
                    n_tensors, n_kv = struct.unpack("<II", f.read(8))

                def _rstr():
                    ln = struct.unpack("<Q" if version >= 2 else "<I", f.read(8 if version >= 2 else 4))[0]
                    return f.read(ln).decode("utf-8", errors="ignore")

                def _rval(vt):
                    if vt == 8:
                        return _rstr()
                    if vt == 9:
                        at, al = struct.unpack("<IQ" if version >= 2 else "<II", f.read(12 if version >= 2 else 8))
                        if at in scalar_sz:
                            f.seek(scalar_sz[at] * al, 1)
                            return None
                        for _ in range(al):
                            _rval(at)
                        return None
                    sz = scalar_sz.get(vt, 0)
                    raw = f.read(sz)
                    if vt == 4:
                        return struct.unpack("<I", raw)[0]
                    if vt == 5:
                        return struct.unpack("<i", raw)[0]
                    return None

                for _ in range(n_kv):
                    k = _rstr()
                    vt = struct.unpack("<I", f.read(4))[0]
                    v = _rval(vt)
                    key = k.partition(".")[2]
                    if key in META_KEYS and isinstance(v, int) and v > 0:
                        raw_metadata[k] = v
                    if k == "general.architecture" and v:
                        arch = str(v).lower()
                    elif k.endswith(".block_count") and isinstance(v, int):
                        blocks = v
                    elif k.endswith(".expert_count") and isinstance(v, int):
                        expert_count = v
                    elif k.endswith(".kv_lora_rank") and isinstance(v, int) and v > 0:
                        is_mla = True

                # Only inspect tensor headers for MoE architectures (zero weight reads)
                metadata.update({key: raw_metadata[f"{arch}.{key}"] for key in META_KEYS if f"{arch}.{key}" in raw_metadata})
                if expert_count <= 1 and arch not in moe_archs:
                    break

                # Detect optional unused MTP layer (blk.<blocks-1>.nextn.*) before summing tensors
                tensors = []
                mtp_blk_prefix = None
                for _ in range(n_tensors):
                    tname = _rstr()
                    nd = struct.unpack("<I", f.read(4))[0]
                    dims = struct.unpack(f"<{nd}Q", f.read(8 * nd))
                    ttype, _ = struct.unpack("<IQ", f.read(12))
                    if ".nextn." in tname and tname.startswith("blk."):
                        parts = tname.split(".")
                        if len(parts) >= 2:
                            mtp_blk_prefix = f"blk.{parts[1]}."
                    tensors.append((tname, dims, ttype))

                for tname, dims, ttype in tensors:
                    if mtp_blk_prefix and tname.startswith(mtp_blk_prefix):
                        continue
                    nel = 1
                    for d in dims:
                        nel *= d
                    bsz, bpb = _GGML_TYPE_INFO.get(ttype, (256, 82))
                    nb = (nel // bsz) * bpb
                    if "_exps." in tname:
                        exp_bytes += nb
                        if tname.startswith("blk."):
                            parts = tname.split(".")
                            if len(parts) >= 2 and parts[1].isdigit():
                                moe_block_ids.add(int(parts[1]))
                    elif any(kw in tname for kw in ("per_layer", "ngram", ".ple_")):
                        metadata["has_ple"] = True
                        continue
                    else:
                        nonexp_bytes += nb
    except Exception:
        cacheable = False

    if blocks <= 0:
        blocks = 40
    nonexp_gb = round(nonexp_bytes / (1024**3), 2)
    exps_gb = round(exp_bytes / (1024**3), 2)
    moe_blocks = len(moe_block_ids)

    if cacheable and mtime is not None:
        try:
            entry = cache.get(full_path) or {}
            entry.update({
                "mtime": mtime,
                "blocks": blocks,
                "arch": arch,
                "expert_count": expert_count,
                "moe_nonexp_gb": nonexp_gb,
                "moe_exps_gb": exps_gb,
                "moe_blocks": moe_blocks,
                "is_mla": is_mla,
                "profile_ver": 4,
                "metadata": metadata,
                "shards": signature,
            })
            cache[full_path] = entry
            _write_model_cache(cache)
        except Exception:
            pass

    return ModelProfile((blocks, arch, expert_count, nonexp_gb, exps_gb, moe_blocks, is_mla), metadata)


def read_gguf_moe_profile(filepath):
    """Return (expert_count, nonexp_gb, exps_gb) for a GGUF model (including multi-part splits)."""
    _, _, expert_count, nonexp_gb, exps_gb, _, _ = read_gguf_full_profile(filepath)
    return expert_count, nonexp_gb, exps_gb


def _kv_bytes_per_token(blocks, is_mla=False, is_q4=False):
    b = max(20, int(blocks or 40))
    if is_mla:
        return b * (320 if is_q4 else 600)
    return b * (4608 if is_q4 else 8704)


def _estimate_kv_gb(ctx, blocks, is_mla=False, is_q4=False):
    """Estimate KV cache size (GiB) for MLA latent-compressed or standard GQA models."""
    return round((ctx * _kv_bytes_per_token(blocks, is_mla=is_mla, is_q4=is_q4)) / (1024**3), 2)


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
                    prev_c = cache.get(full_path) or {}
                    prev_c.update({"mtime": mtime, "blocks": blocks, "size_gb": size_gb, "arch": arch})
                    cache[full_path] = prev_c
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
            _write_model_cache(cache)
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


def calc_strategy(filepath, choice, is_oversized, target_vram=None, opt_choice="1", slots=1):
    total_ram, used_ram, avail_ram = get_system_ram_info()
    gpu_name, total_vram, used_vram, free_vram = get_system_vram_info()

    try:
        total_bytes, _, _, _, _ = get_gguf_total_size_info(filepath)
        size_gb = round(total_bytes / (1024**3), 2) if total_bytes > 0 else 5.0
    except Exception as e:
        print(f"[WARNING] calc_strategy: cannot read model size ({filepath}): {e}", file=sys.stderr)
        size_gb = 5.0

    profile = read_gguf_full_profile(filepath)
    blocks, arch, expert_count, moe_nonexp_gb, moe_exps_gb, moe_blocks, is_mla = profile
    if blocks <= 0:
        blocks = 40
    gb_per_layer = max(0.05, size_gb / blocks)
    is_giant_moe_ple = expert_count > 1 and (getattr(profile, "metadata", {}).get("has_ple") or arch in ("qwen4exp", "qwen3next"))

    opt = str(opt_choice).strip() if opt_choice else "1"

    # Dynamically budget VRAM & RAM based on the selected optimization tier
    reserve, ram_reserve, opt_label = {
        "1": (0.8, 2.5, "Fast Cleanup"),
        "2": (0.6, 2.0, "Extreme Cleanup"),
        "3": (1.6, 3.0, "RAM Trim Only"),
    }.get(opt, (1.5, 3.0, "As-Is (Unoptimized)"))
    gpu_total_budget = max(0.0, min(free_vram, total_vram - reserve))
    avail_ram_budget = max(0.0, min(avail_ram, total_ram - ram_reserve))
    if opt == "4":
        avail_ram_budget = max(0.0, avail_ram - ram_reserve)

    def emit(ngl, ctx, mode, flags, remaining, weights, applied):
        host_kv = ngl == 0 or "-nkvo" in flags
        cpu_weights = max(0.0, size_gb - weights)
        if "-lm none" not in flags:
            cpu_weights = min(cpu_weights, avail_ram_budget * 0.5)
        budget = (avail_ram_budget - cpu_weights - 0.5 if host_kv
                  else gpu_total_budget - weights - 0.4)
        total = fit_context(profile, ctx, slots, budget, "q4_0" in flags)
        mode = re.sub(rf"(?<![0-9]){ctx}(?![0-9])", str(total), mode)
        if not host_kv and total < ctx:
            applied = max(weights, applied - (ctx - total) * kv_bytes(profile, "q4_0" in flags) / 1024**3)
        _bat_write(f"{ngl}:{total}:{mode}:{flags}:{remaining}:{weights:.1f}:{applied:.1f}:{blocks}\n")

    if total_vram > 0.5 and gpu_total_budget < 1.0 and str(choice) != "5":
        flags = "-lm mmap -nr -cram 512 -nkvo -ctk q8_0 -ctv q8_0"
        emit(0, 8192, "Low free VRAM - CPU fallback", flags, blocks, 0.0, 0.0)
        return

    # RAM-fitting non-PLE MoEs (e.g. GLM-4.7-Flash 17G, Qwen-35B, Gemma-26B):
    # prefer -ngl 99 + -ncmoe N (partial MoE resident in VRAM) + -lm none to avoid mmap page-fault stalls
    full_gpu_fit = str(choice) == "1" and size_gb + 8192 * kv_bytes(profile) / 1024**3 + 0.6 <= gpu_total_budget
    is_ram_fitting_moe = (
        not is_giant_moe_ple
        and expert_count > 1
        and moe_exps_gb > 0.0
        and size_gb <= max(16.0, total_ram - 6.0)
        and (
            str(choice) != "1"
            or size_gb > gpu_total_budget - 1.2
        )
    )
    # Keep fixed placement by default. H opts into the budgeted, adaptive cache.
    hot_requested = (str(choice) == "1" and is_ram_fitting_moe and total_vram > 0.5
                     and os.environ.get("QIDONG_GPU_HANDOFF") == "1"
                     and os.environ.get("QIDONG_HOT_EXPERTS") == "1")
    if is_ram_fitting_moe and not hot_requested and not full_gpu_fit and total_vram > 0.5:
        sampling = "--temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0" if arch.startswith("qwen") else (
            "--temp 1.0 --top-p 0.95" if (arch in ("deepseek2", "glm5-next", "glm4moe", "glm4moe_lite") or arch.startswith("glm")) else ""
        )
        samp_tail = f" {sampling}" if sampling else ""
        safe_vram_pool = min(gpu_total_budget, max(1.0, total_vram - 0.8))
        base_nonexp = moe_nonexp_gb if moe_nonexp_gb >= 0.5 else 1.5
        eff_moe_blks = max(1, moe_blocks or max(1, blocks - 1))
        gb_per_moe = max(0.08, moe_exps_gb / eff_moe_blks)

        def _fit_ncmoe(vram_limit: float, kv_gb_on_gpu: float, compute_margin: float = 0.75):
            if vram_limit < base_nonexp + kv_gb_on_gpu + 0.45:
                return None, 0.0
            vram_for_moe = max(0.0, vram_limit - base_nonexp - kv_gb_on_gpu - compute_margin)
            gpu_moe_layers = min(eff_moe_blks, max(0, int(vram_for_moe / gb_per_moe)))
            ncmoe_val = max(0, min(blocks, blocks - gpu_moe_layers))
            gpu_used_est = round(min(total_vram, base_nonexp + gpu_moe_layers * gb_per_moe), 1)
            return ncmoe_val, gpu_used_est

        def _ram_load_mode(cpu_weights_gb: float, kv_host_gb: float) -> str:
            # Use -lm none when RAM comfortably fits CPU-resident experts + KV; else fall back to mmap -nr
            if avail_ram_budget >= cpu_weights_gb + kv_host_gb + 2.5:
                return "-lm none -cram 1024"
            return "-lm mmap -nr -cram 512"

        if str(choice) == "5":
            ngl = 0
            ctx = 65536 if (is_mla and avail_ram_budget >= size_gb + 4.0) else (32768 if avail_ram_budget >= size_gb + 6.0 else 16384)
            applied_vram = 0.0
            model_vram_est = 0.0
            remain_layers = blocks
            load_flag = _ram_load_mode(size_gb, (ctx) * kv_bytes(profile, False) / 1024**3)
            flags = f"{load_flag} -ctk q8_0 -ctv q8_0{samp_tail}"
            mode = f"MoE Pure RAM ({ctx} ctx - {'Full RAM -lm none' if '-lm none' in load_flag else 'mmap On-Demand'} - {opt_label})"
        elif str(choice) == "1" and size_gb <= gpu_total_budget - (32768 if is_mla else 16384) * kv_bytes(profile, False) / 1024**3 - 0.6:
            ngl = 99
            ctx = 32768 if (is_mla or gpu_total_budget - size_gb >= 2.2) else 16384
            kv_res = (ctx) * kv_bytes(profile, False) / 1024**3
            model_vram_est = size_gb
            applied_vram = round(min(total_vram, size_gb + kv_res + 0.4), 1)
            remain_layers = 0
            flags = f"-cram 1024 -ctk q8_0 -ctv q8_0{samp_tail}"
            mode = f"MoE Full VRAM Turbo ({ctx} ctx - All GPU - {opt_label})"
        elif str(choice) == "1":
            ctx = 8192
            kv_res = (ctx) * kv_bytes(profile, False) / 1024**3
            ncmoe_val, model_vram_est = None, 0.0
            desired_moe_vram = max(2.2, min(4.2, moe_exps_gb * 0.28))
            for c_try in (32768, 16384, 8192):
                k_try = (c_try) * kv_bytes(profile, False) / 1024**3
                n_try, m_try = _fit_ncmoe(safe_vram_pool, k_try, compute_margin=0.8)
                if n_try is not None and (safe_vram_pool - base_nonexp - k_try - 0.8 >= desired_moe_vram or c_try == 8192):
                    ctx, kv_res, ncmoe_val, model_vram_est = c_try, k_try, n_try, m_try
                    break
            if ncmoe_val is None:
                weights_budget = max(0.0, safe_vram_pool - 0.6)
                ngl = min(blocks - 2, max(0, int(weights_budget / gb_per_layer)))
                model_vram_est = round(ngl * gb_per_layer, 1)
                remain_layers = blocks - ngl
                applied_vram = round(min(total_vram, model_vram_est + 0.5), 1)
                cpu_gb = max(0.0, size_gb - model_vram_est)
                load_flag = _ram_load_mode(cpu_gb, kv_res)
                flags = f"{load_flag} -nkvo -ctk q8_0 -ctv q8_0{samp_tail}"
                mode = f"MoE low VRAM fallback ({ctx} ctx - GPU {ngl}/{blocks} layers - KV in RAM - {opt_label})"
            else:
                ngl = 99
                remain_layers = 0
                applied_vram = round(min(total_vram, model_vram_est + kv_res + 0.4), 1)
                cpu_gb = max(0.0, size_gb - model_vram_est)
                load_flag = _ram_load_mode(cpu_gb, 0.0)
                moe_part = f"-ncmoe {ncmoe_val}" if ncmoe_val > 0 else ""
                flags = f"{moe_part} {load_flag} -ctk q8_0 -ctv q8_0{samp_tail}".strip()
                gpu_m = max(0, blocks - ncmoe_val)
                mode = f"MoE Resident Split ({ctx} ctx - GPU {gpu_m}/{blocks}L - {opt_label})"
        elif str(choice) == "2":
            ctx = 65536 if (is_mla and avail_ram_budget >= 12.0) else (49152 if avail_ram_budget >= 18.0 else 32768)
            kv_host = (ctx) * kv_bytes(profile, False) / 1024**3
            ncmoe_val, model_vram_est = _fit_ncmoe(safe_vram_pool, 0.0, compute_margin=0.7)
            if ncmoe_val is None:
                weights_budget = max(0.0, safe_vram_pool - 0.6)
                ngl = min(blocks - 1, max(0, int(weights_budget / gb_per_layer)))
                model_vram_est = round(ngl * gb_per_layer, 1)
                remain_layers = blocks - ngl
                applied_vram = round(min(total_vram, model_vram_est + 0.4), 1)
                load_flag = _ram_load_mode(max(0.0, size_gb - model_vram_est), kv_host)
                flags = f"{load_flag} -nkvo -ctk q8_0 -ctv q8_0{samp_tail}"
                mode = f"MoE Long Ctx Fallback ({ctx} ctx - GPU {ngl}/{blocks}L - KV in RAM - {opt_label})"
            else:
                ngl = 99
                remain_layers = 0
                applied_vram = round(min(total_vram, model_vram_est + 0.4), 1)
                load_flag = _ram_load_mode(max(0.0, size_gb - model_vram_est), kv_host)
                moe_part = f"-ncmoe {ncmoe_val}" if ncmoe_val > 0 else ""
                flags = f"{moe_part} {load_flag} -nkvo -ctk q8_0 -ctv q8_0{samp_tail}".strip()
                gpu_m = max(0, blocks - ncmoe_val)
                mode = f"MoE Long Ctx Resident ({ctx} ctx - GPU {gpu_m}/{blocks}L - KV in RAM - {opt_label})"
        elif str(choice) == "3":
            reserved_free = min(4.2 if opt in ("1", "2") else 5.0, round(total_vram * 0.4, 1))
            budget3 = min(safe_vram_pool, round(max(2.0, total_vram - reserved_free), 1))
            ctx = 32768 if is_mla else 16384
            kv_host = (ctx) * kv_bytes(profile, True) / 1024**3
            ncmoe_val, model_vram_est = _fit_ncmoe(budget3, 0.0, compute_margin=0.6)
            if ncmoe_val is None:
                weights_budget = max(0.0, budget3 - 0.5)
                ngl = min(blocks - 1, max(0, int(weights_budget / gb_per_layer)))
                model_vram_est = round(ngl * gb_per_layer, 1)
                remain_layers = blocks - ngl
                applied_vram = round(min(total_vram, model_vram_est + 0.4), 1)
                load_flag = _ram_load_mode(max(0.0, size_gb - model_vram_est), kv_host)
                flags = f"{load_flag} -nkvo -ctk q4_0 -ctv q4_0{samp_tail}"
            else:
                ngl = 99
                remain_layers = 0
                applied_vram = round(min(total_vram, model_vram_est + 0.4), 1)
                load_flag = _ram_load_mode(max(0.0, size_gb - model_vram_est), kv_host)
                moe_part = f"-ncmoe {ncmoe_val}" if ncmoe_val > 0 else ""
                flags = f"{moe_part} {load_flag} -nkvo -ctk q4_0 -ctv q4_0{samp_tail}".strip()
            mode = f"MoE Balanced Resident ({ctx} ctx - ~{reserved_free:.1f}G VRAM Reserved - {opt_label})"
        elif str(choice) == "4":
            target_str = str(target_vram).strip().lower() if target_vram else "6.0"
            m_num = re.search(r"(\d+(?:\.\d+)?)", target_str)
            target = float(m_num.group(1)) if m_num else 6.0
            max_safe = round(max(0.0, gpu_total_budget - 0.2), 1)
            applied_vram = round(min(max(0.0, target), max_safe), 1)
            ctx = 32768 if is_mla else 16384
            kv_host = (ctx) * kv_bytes(profile, False) / 1024**3
            ncmoe_val, model_vram_est = _fit_ncmoe(applied_vram, 0.0, compute_margin=0.45)
            if ncmoe_val is None:
                target_w = max(0.5, applied_vram - 0.3)
                ngl = min(blocks - 1, max(0, int(target_w / gb_per_layer)))
                model_vram_est = round(ngl * gb_per_layer, 1)
                remain_layers = blocks - ngl
                load_flag = _ram_load_mode(max(0.0, size_gb - model_vram_est), kv_host)
                flags = f"{load_flag} -nkvo -ctk q8_0 -ctv q8_0{samp_tail}"
                mode = f"MoE Custom VRAM ({applied_vram}G Cap - GPU {ngl}/{blocks}L - {opt_label})"
            else:
                ngl = 99
                remain_layers = 0
                load_flag = _ram_load_mode(max(0.0, size_gb - model_vram_est), kv_host)
                moe_part = f"-ncmoe {ncmoe_val}" if ncmoe_val > 0 else ""
                flags = f"{moe_part} {load_flag} -nkvo -ctk q8_0 -ctv q8_0{samp_tail}".strip()
                gpu_m = max(0, blocks - ncmoe_val)
                mode = f"MoE Custom Resident ({applied_vram}G Cap - GPU {gpu_m}/{blocks}L - {opt_label})"
        else:
            ctx = 32768 if is_mla else 16384
            kv_res = (ctx) * kv_bytes(profile, False) / 1024**3
            ncmoe_val, model_vram_est = _fit_ncmoe(safe_vram_pool, kv_res, compute_margin=0.8)
            ngl = 99
            remain_layers = 0
            if ncmoe_val is None:
                ncmoe_val = blocks
                model_vram_est = base_nonexp
            applied_vram = round(min(total_vram, model_vram_est + kv_res + 0.4), 1)
            load_flag = _ram_load_mode(max(0.0, size_gb - model_vram_est), 0.0)
            moe_part = f"-ncmoe {ncmoe_val}" if ncmoe_val > 0 else ""
            flags = f"{moe_part} {load_flag} -ctk q8_0 -ctv q8_0{samp_tail}".strip()
            mode = f"MoE Default Resident ({ctx} ctx - {opt_label})"
        emit(ngl, ctx, mode, flags, remain_layers, model_vram_est, applied_vram)
        return

    # Giant MoE (>RAM or PLE such as Qwen3.8-Flash-Next, GLM-5.3-Flash, Qwen3-122B) via -cmoe + mmap streaming
    is_generic_moe_offload = (
        expert_count > 1 and moe_exps_gb > 0.0 and size_gb > gpu_total_budget - 0.5
    )
    if not full_gpu_fit and (is_giant_moe_ple or is_generic_moe_offload or hot_requested):
        if arch.startswith("qwen"):
            sampling = "--temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0"
        elif arch in ("deepseek2", "glm5-next", "glm4moe", "glm4moe_lite") or arch.startswith("glm"):
            sampling = "--temp 1.0 --top-p 0.95"
        else:
            sampling = ""
        samp_tail = f" {sampling}" if sampling else ""
        base_nonexp_vram = moe_nonexp_gb or max(0.5, size_gb - moe_exps_gb)

        moe_tag = "MoE+PLE" if is_giant_moe_ple else "MoE"
        if is_giant_moe_ple:
            lazy_flags = "-lm mmap -lzm on"
        elif size_gb >= 28.0:
            lazy_flags = "-lm mmap -lzm on -nr -cram 512"
        else:
            lazy_flags = "-lm mmap -nr -cram 512"
        safe_vram_pool = min(gpu_total_budget, max(1.0, total_vram - 1.0)) if total_vram > 0.5 else 0.0

        def _calc_auto_cache_mib(kv_res_gb: float, margin_gb: float = 1.4) -> int:
            avail_gb = max(0.0, safe_vram_pool - base_nonexp_vram - kv_res_gb - margin_gb)
            capacity = int(min(avail_gb, moe_exps_gb) * 1024) // 256 * 256
            limit = os.environ.get("QIDONG_EXPERT_MIB", "")
            if re.fullmatch(r"[1-9][0-9]{0,7}", limit):
                limit_mib = int(limit)
                if limit_mib % 256 == 0:
                    return min(capacity, limit_mib)
            return capacity

        if total_vram <= 0.5 or str(choice) == "5":
            ngl = 0
            ctx = 16384
            applied_vram = 0.0
            model_vram_est = 0.0
            remain_layers = blocks
            flags = f"{lazy_flags} -ctk q8_0 -ctv q8_0{samp_tail}"
            mode = f"{moe_tag} Pure RAM ({ctx} ctx - mmap Streaming - {opt_label})"
        elif str(choice) == "1":
            if safe_vram_pool < base_nonexp_vram + 0.8:
                ctx = 8192
                kv_res = (ctx) * kv_bytes(profile, False) / 1024**3
                kv_on_host = kv_res + 0.8 > safe_vram_pool
                kv_flag = "-nkvo " if kv_on_host else ""
                kv_on_gpu = 0.0 if kv_on_host else kv_res
                ngl = min(blocks - 2, max(0, int(max(0.0, safe_vram_pool - kv_on_gpu - 0.6) / max(0.05, base_nonexp_vram / blocks))))
                model_vram_est = round(min(total_vram, ngl * (base_nonexp_vram / blocks)), 1)
                applied_vram = round(min(total_vram, model_vram_est + kv_on_gpu + 0.4), 1)
                remain_layers = max(0, blocks - ngl)
                flags = f"-cmoe {lazy_flags} {kv_flag}-ctk q8_0 -ctv q8_0{samp_tail}"
                mode = f"{moe_tag} Low VRAM Safety ({ctx} ctx - GPU {ngl}/{blocks}L - {opt_label})"
            else:
                ngl = 99
                headroom = safe_vram_pool - base_nonexp_vram
                # With H selected, leave room for at least one 256 MiB cache step.
                min_cache_gib = 0.25 if hot_requested else 0.0
                ctx = next((n for n in (32768, 16384, 8192, 4096)
                            if n * kv_bytes(profile) / 1024**3 + 1.6 + min_cache_gib <= headroom), 2048)
                kv_res = ctx * kv_bytes(profile) / 1024**3
                moe_cache = _calc_auto_cache_mib(kv_res_gb=kv_res, margin_gb=1.2 if is_mla else 1.6)
                model_vram_est = round(min(total_vram, base_nonexp_vram + moe_cache / 1024.0), 1)
                applied_vram = round(min(total_vram, model_vram_est + kv_res + 0.3), 1)
                remain_layers = 0
                cache_part = f"--moe-cache-mib {moe_cache} " if moe_cache >= 256 else ""
                flags = f"-cmoe {cache_part}{lazy_flags} -ctk q8_0 -ctv q8_0{samp_tail}"
                mode = f"{moe_tag} Hybrid ({ctx} ctx - {moe_cache}M MoE Cache - mmap Streaming - {opt_label})"
        elif str(choice) == "2":
            if safe_vram_pool < base_nonexp_vram + 0.5:
                ctx = 32768 if avail_ram_budget >= 16.0 else 16384
                ngl = min(blocks - 1, max(1, int(max(0.5, safe_vram_pool - 0.5) / max(0.05, base_nonexp_vram / blocks))))
                model_vram_est = round(min(total_vram, ngl * (base_nonexp_vram / blocks)), 1)
                applied_vram = round(min(total_vram, model_vram_est + 0.4), 1)
                remain_layers = max(0, blocks - ngl)
                flags = f"-cmoe {lazy_flags} -nkvo -ctk q8_0 -ctv q8_0{samp_tail}"
                mode = f"{moe_tag} Long Ctx Low VRAM ({ctx} ctx - {ngl}/{blocks}L - KV in RAM - {opt_label})"
            else:
                ngl = 99
                moe_cache = _calc_auto_cache_mib(kv_res_gb=0.0, margin_gb=1.2)
                ctx = 65536 if (is_mla and avail_ram_budget >= 16.0 and not is_giant_moe_ple) else (49152 if avail_ram_budget >= 18.0 else 32768)
                model_vram_est = round(min(total_vram, base_nonexp_vram + moe_cache / 1024.0), 1)
                applied_vram = round(min(total_vram, model_vram_est + 0.5), 1)
                remain_layers = 0
                cache_part = f"--moe-cache-mib {moe_cache} " if moe_cache >= 256 else ""
                flags = f"-cmoe {cache_part}{lazy_flags} -nkvo -ctk q8_0 -ctv q8_0{samp_tail}"
                mode = f"{moe_tag} Long Context ({ctx} ctx - KV in RAM - {moe_cache}M Cache - {opt_label})"
        elif str(choice) == "3":
            reserved_free = min(4.2 if opt in ("1", "2") else 4.8, round(total_vram * 0.4, 1))
            budget3 = min(safe_vram_pool, round(max(1.5, total_vram - reserved_free), 1))
            ctx = 16384
            if budget3 < base_nonexp_vram + 0.5:
                ngl = min(blocks - 1, max(1, int(max(0.5, budget3 - 0.5) / max(0.05, base_nonexp_vram / blocks))))
                model_vram_est = round(min(total_vram, ngl * (base_nonexp_vram / blocks)), 1)
                applied_vram = round(min(total_vram, model_vram_est + 0.4), 1)
                remain_layers = max(0, blocks - ngl)
                flags = f"-cmoe {lazy_flags} -nkvo -ctk q4_0 -ctv q4_0{samp_tail}"
            else:
                ngl = 99
                moe_cache = min(1024, max(0, int((max(0.0, budget3 - 0.6 - base_nonexp_vram)) * 1024) // 256 * 256))
                model_vram_est = round(min(total_vram, base_nonexp_vram + moe_cache / 1024.0), 1)
                applied_vram = round(min(total_vram, model_vram_est + 0.5), 1)
                remain_layers = 0
                cache_part = f"--moe-cache-mib {moe_cache} " if moe_cache >= 256 else ""
                flags = f"-cmoe {cache_part}{lazy_flags} -nkvo -ctk q4_0 -ctv q4_0{samp_tail}"
            mode = f"{moe_tag} Balanced ({ctx} ctx - ~{reserved_free:.1f}G VRAM Reserved - mmap - {opt_label})"
        elif str(choice) == "4":
            target_str = str(target_vram).strip().lower() if target_vram else "6.0"
            m_num = re.search(r"(\d+(?:\.\d+)?)", target_str)
            target = float(m_num.group(1)) if m_num else 6.0
            max_safe = round(max(0.0, gpu_total_budget - 0.2), 1)
            applied_vram = round(min(max(0.0, target), max_safe), 1)
            min_gpu_need = max(2.5, base_nonexp_vram + 0.5)
            if applied_vram < min_gpu_need:
                ngl = 0
                model_vram_est = 0.0
                remain_layers = blocks
                flags = f"{lazy_flags} -nkvo -ctk q8_0 -ctv q8_0{samp_tail}"
                mode = f"{moe_tag} Low VRAM Fallback RAM ({applied_vram}G Cap - mmap - {opt_label})"
            else:
                ngl = 99
                moe_cache = (max(0, int((applied_vram - base_nonexp_vram - 0.5) * 1024)) // 256) * 256
                model_vram_est = applied_vram
                remain_layers = 0
                cache_flag = f"--moe-cache-mib {moe_cache} " if moe_cache >= 256 else ""
                flags = f"-cmoe {cache_flag}{lazy_flags} -nkvo -ctk q8_0 -ctv q8_0{samp_tail}"
                mode = f"{moe_tag} Custom VRAM ({applied_vram}G Cap - {moe_cache}M Cache - mmap - {opt_label})"
            ctx = 16384
        else:
            ngl = 99
            ctx = 16384
            moe_cache = _calc_auto_cache_mib(kv_res_gb=0.8, margin_gb=1.4)
            model_vram_est = round(min(total_vram, base_nonexp_vram + moe_cache / 1024.0), 1)
            applied_vram = round(min(total_vram, model_vram_est + 0.8), 1)
            remain_layers = 0
            cache_part = f"--moe-cache-mib {moe_cache} " if moe_cache >= 256 else ""
            flags = f"-cmoe {cache_part}{lazy_flags} -ctk q8_0 -ctv q8_0{samp_tail}"
            mode = f"{moe_tag} Default Hybrid ({ctx} ctx - {moe_cache}M Cache - mmap - {opt_label})"
        emit(ngl, ctx, mode, flags, remain_layers, model_vram_est, applied_vram)
        return

    # Force safe CPU/RAM strategy whenever no dedicated GPU VRAM is detected
    if total_vram <= 0.5:
        ngl = 0
        applied_vram = 0.0
        model_vram_est = 0.0
        remain_layers = blocks
        avail_kv_gb = max(1.0, avail_ram_budget - size_gb)
        gb_per_token = kv_bytes(profile, False) / (1024**3)
        raw_tokens = int(avail_kv_gb / gb_per_token)
        if raw_tokens >= 65536: ctx = 65536
        elif raw_tokens >= 32768: ctx = 32768
        elif raw_tokens >= 16384: ctx = 16384
        else: ctx = max(4096, (raw_tokens // 2048) * 2048)
        flags = "-ctk q8_0 -ctv q8_0"
        mode = f"CPU-Only Pure RAM Mode ({ctx} ctx - No Dedicated GPU - {opt_label})"
        emit(ngl, ctx, mode, flags, remain_layers, model_vram_est, applied_vram)
        return

    if str(choice) == "1":  # Full VRAM / Max GPU Acceleration
        scratch = 0.5
        bytes_per_token = kv_bytes(profile, False)
        kv_min = 8192 * bytes_per_token / (1024**3)
        weight_limit = max(0.0, gpu_total_budget - scratch - kv_min)
        if size_gb <= weight_limit:
            ngl = 99
            weight_gb = size_gb
            remain_layers = 0
            ctx_limit = 131072
        else:
            ngl = min(blocks - 1, int(weight_limit / gb_per_layer))
            weight_gb = ngl * gb_per_layer
            remain_layers = blocks - ngl
            ctx_limit = 16384
        raw_tokens = int(max(0.0, gpu_total_budget - weight_gb - scratch) * (1024**3) / bytes_per_token)
        ctx = next((n for n in (131072, 65536, 49152, 32768, 24576, 16384, 12288, 8192)
                    if n <= min(ctx_limit, raw_tokens)), 8192)
        model_vram_est = round(weight_gb, 1)
        applied_vram = round(weight_gb + ctx * bytes_per_token / (1024**3) + scratch, 1) if ngl else 0.0
        mode = f"Max GPU offload ({ctx} ctx - {min(ngl, blocks)}/{blocks} GPU layers - {opt_label})"
        flags = "-ctk q8_0 -ctv q8_0"

    elif str(choice) == "2":  # VRAM Weights + System RAM KV Context
        weights_budget = round(max(0.0, gpu_total_budget - 0.3), 2)
        if size_gb <= weights_budget:
            ngl = 99
            model_vram_est = size_gb
            remain_layers = 0
            applied_vram = round(min(total_vram, size_gb + 0.3), 1)
            model_ram = 0.0
        else:
            ngl = min(blocks - 1, max(0, int(weights_budget / gb_per_layer)))
            model_vram_est = round(ngl * gb_per_layer, 1)
            remain_layers = blocks - ngl
            applied_vram = round(min(total_vram, model_vram_est + 0.3), 1)
            model_ram = max(0.0, size_gb - model_vram_est)

        avail_kv_ram = max(1.0, avail_ram_budget - model_ram)
        gb_per_token = kv_bytes(profile, False) / (1024**3)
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
        applied_vram = round(min(gpu_total_budget, total_vram - reserved_free), 1)
        target_weights_vram = max(0.0, applied_vram - 0.8)
        ngl = min(blocks, int(target_weights_vram / gb_per_layer))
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
        gb_per_token = kv_bytes(profile, True) / (1024**3)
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

        max_safe_budget = round(max(0.0, gpu_total_budget - 0.2), 1)
        applied_vram = round(min(target, max_safe_budget), 1)

        target_weights = max(0.0, applied_vram - 0.3)
        if size_gb <= target_weights:
            ngl = 99
            model_vram_est = size_gb
            remain_layers = 0
            applied_vram = round(min(total_vram, size_gb + 0.3), 1)
            model_ram = 0.0
        else:
            ngl = min(blocks - 1, int(target_weights / gb_per_layer))
            model_vram_est = round(ngl * gb_per_layer, 1)
            remain_layers = blocks - ngl
            applied_vram = round(min(total_vram, model_vram_est + 0.3), 1)
            model_ram = max(0.0, size_gb - model_vram_est)

        avail_kv_ram = max(1.0, avail_ram_budget - model_ram)
        gb_per_token = kv_bytes(profile, False) / (1024**3)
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
        gb_per_token = kv_bytes(profile, False) / (1024**3)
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

    emit(ngl, ctx, mode, flags, remain_layers, model_vram_est, applied_vram)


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

    nkvo = "-nkvo" in extra_flags or ngl == 0
    is_cmoe = "-cmoe" in extra_flags
    m_ncmoe = re.search(r"-ncmoe\s+(\d+)", extra_flags)
    ncmoe_layers = int(m_ncmoe.group(1)) if m_ncmoe else 0
    is_ncmoe = ncmoe_layers > 0 and ngl > 0
    moe_cache_gb = 0.0
    if is_cmoe:
        m_cache = re.search(r"--moe-cache-mib\s+(\d+)", extra_flags)
        if m_cache:
            moe_cache_gb = round(int(m_cache.group(1)) / 1024.0, 2)

    profile = read_gguf_full_profile(filepath)
    _, _, _, real_nonexp_gb, real_exps_gb, real_moe_blks, is_mla = profile
    kv_gb = round(ctx * kv_bytes(profile, "q4_0" in extra_flags) / 1024**3, 2)

    if is_ncmoe:
        eff_moe = max(1, real_moe_blks or max(1, total_blocks - 1))
        base_nonexp = real_nonexp_gb if real_nonexp_gb >= 0.5 else 1.5
        gpu_moe_layers = max(0, total_blocks - ncmoe_layers)
        gb_per_moe = (real_exps_gb / eff_moe) if real_exps_gb > 0.1 else 0.35
        gpu_layers = total_blocks
        cpu_layers = 0
        gpu_weights = round(min(size_gb, base_nonexp + min(eff_moe, gpu_moe_layers) * gb_per_moe), 2)
        cpu_weights = round(max(0.0, size_gb - gpu_weights), 2)
        cuda_scratch = 0.35
        model_vram_total = round(gpu_weights + (0.0 if nkvo else kv_gb) + cuda_scratch, 1)
        model_ram_total = round(cpu_weights + (kv_gb if nkvo else 0.0) + 0.5, 1)
    elif is_cmoe and ngl > 0:
        gpu_layers = min(ngl, total_blocks)
        cpu_layers = total_blocks - gpu_layers
        base_nonexp = real_nonexp_gb if real_nonexp_gb >= 0.8 else 5.2
        gpu_weights = round(base_nonexp * gpu_layers / total_blocks + moe_cache_gb, 2)
        cpu_weights = round(max(0.0, size_gb - gpu_weights), 2)
        cuda_scratch = 0.4 if gpu_layers < total_blocks else 0.6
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

    kv_vram_desc = "0.00 GB (Stored in system RAM)" if nkvo else f"{kv_gb:.2f} GB (Resident in VRAM)"
    kv_ram_desc = f"{kv_gb:.2f} GB (Resident in System RAM)" if nkvo else "0.00 GB (Resident in GPU VRAM)"
    if is_ncmoe:
        gpu_w_desc = f"All non-expert layers + {max(0, total_blocks - ncmoe_layers)}/{total_blocks} MoE layers in VRAM"
        cpu_w_label = "RAM MoE Experts"
        cpu_w_desc = f"CPU P-cores + {ncmoe_layers} MoE expert layers ({'RAM-resident -lm none' if '-lm none' in extra_flags else 'mmap streaming'})"
    elif is_cmoe:
        gpu_w_desc = f"{gpu_layers}/{total_blocks} non-expert layers + {moe_cache_gb:.1f} GB MoE cache in VRAM"
        cpu_w_label = "MoE Experts   "
        cpu_w_desc = "CPU P-cores + mmap streaming (-lm mmap)"
    else:
        gpu_w_desc = f"{gpu_layers}/{total_blocks} layers on GPU, {offload_pct}%"
        cpu_w_label = "CPU Layers    "
        cpu_w_desc = f"{cpu_layers} layers on CPU"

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
        try:
            calc_strategy(sys.argv[2], sys.argv[3], sys.argv[4], target, opt, int(sys.argv[7]) if len(sys.argv) > 7 else 1)
        except ValueError as error:
            print(error, file=sys.stderr)
            raise SystemExit(2)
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
