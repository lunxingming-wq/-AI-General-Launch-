"""Select the version-matched engine and provide per-GGUF hot expert profiles."""
import hashlib
from functools import lru_cache
import json
import os
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parent
ENGINE = ROOT / "tools" / "gpu-handoff"
MANIFEST = ENGINE / "engine.json"


def _original(path):
    import shutil
    resolved = Path(shutil.which(str(path)) or path).resolve()
    if resolved.name.lower() != "llama-server.exe" or not resolved.is_file():
        raise ValueError("Select the standard llama-server.exe first.")
    return resolved


def _fingerprint(original):
    return hashlib.sha256(original.with_name("llama.dll").read_bytes()).hexdigest()


def _check_files():
    for name in ("llama-server-idle.exe", "llama-server-idle-impl.dll", "llama.dll"):
        if not (ENGINE / name).is_file():
            raise ValueError("Missing optional engine file: " + name)


def _check_engine(original=None):
    if not MANIFEST.is_file():
        raise ValueError("No registered handoff build.")
    _check_files()
    info = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if not isinstance(info, dict) or not isinstance(info.get("original"), str):
        raise ValueError("Invalid engine manifest.")
    current = _original(original or info["original"])
    if current != Path(info["original"]).resolve() or _fingerprint(current) != info.get("sha256"):
        raise ValueError("The standard engine changed. Rebuild its matching handoff variant.")
    return ENGINE / "llama-server-idle.exe"


def _check_drawing():
    from comfy_launcher import portable_root
    worker = portable_root() / "ComfyUI"
    if (not (worker / "qidong_drawing.py").is_file()
            or "from qidong_drawing import DrawingLease" not in (worker / "main.py").read_text("utf-8")):
        raise ValueError("Install the ComfyUI handoff patch and restart the drawing worker.")


def main():
    import argparse
    import sys
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    parser = argparse.ArgumentParser(description="Register or check the optional GPU handoff build.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--register", choices=("1579b0254", "7f6ead10d"), metavar="REVISION")
    parser.add_argument("--original", help="Standard llama-server.exe from the same source revision")
    args = parser.parse_args()
    try:
        if args.register:
            if not args.original:
                parser.error("--register requires --original")
            _check_files()
            original = _original(args.original)
            if original.parent == ENGINE:
                raise ValueError("Keep the standard engine outside tools/gpu-handoff.")
            record = {"original": str(original), "revision": args.register, "sha256": _fingerprint(original)}
            MANIFEST.write_text(json.dumps(record), encoding="utf-8")
            print("[G] Registered the local engine. Run --check after installing the ComfyUI patch.")
        else:
            _check_engine(args.original)
            _check_drawing()
            print("[G] Local handoff files found.")
    except (OSError, RuntimeError, ValueError) as error:
        print(f"[G] {error} See extensions/README.md.")
        return 1
    return 0


def _profile_enabled(args):
    # Only the dynamic cache tracks expert visits. Draft models share the process.
    cache = "0"
    for i, arg in enumerate(args):
        key, sep, value = arg.partition("=")
        if key in ("--model-draft", "-md", "--draft-model"):
            return False
        if key == "--moe-cache-mib":
            cache = value if sep else args[i + 1] if i + 1 < len(args) else "0"
    return bool(re.fullmatch(r"[0-9]+", cache) and cache.strip("0"))


def prepare(command):
    env = os.environ.copy()
    for key in ("QIDONG_GPU_LEASE", "QIDONG_EXPERT_PROFILE", "QIDONG_IDLE_EVENT"):
        env.pop(key, None)
    if env.get("QIDONG_GPU_HANDOFF") != "1" or "-m" not in command:
        return command, env
    args = list(command)
    # An allocation retry already points to the handoff binary.
    retried = Path(command[0]).resolve() == ENGINE / "llama-server-idle.exe"
    args[0] = str(_check_engine(None if retried else command[0]))
    if not any(a == "--sleep-idle-seconds" or a.startswith("--sleep-idle-seconds=") for a in args):
        args += ["--sleep-idle-seconds", "900"]
    port = args[args.index("--port") + 1] if "--port" in args else next(
        (a.split("=", 1)[1] for a in args if a.startswith("--port=")), "8080")
    env["QIDONG_IDLE_EVENT"] = idle_event_name(port)
    state = Path(env["LOCALAPPDATA"]) / "qidong" / "gpu-handoff"
    state.mkdir(parents=True, exist_ok=True)
    env["QIDONG_GPU_LEASE"] = str(state / "gpu.lock")
    if _profile_enabled(args):
        model = Path(args[args.index("-m") + 1]).resolve()
        part = re.fullmatch(r"(.+)-\d{5}-of-(\d{5})\.gguf", model.name, re.I)
        files = [model] if not part else [
            model.with_name(f"{part[1]}-{i:05d}-of-{part[2]}.gguf") for i in range(1, int(part[2]) + 1)]
        fingerprint = hashlib.sha256()
        for f in files:
            st = f.stat()
            fingerprint.update(f"{os.path.normcase(str(f))}\0{st.st_size}\0{st.st_mtime_ns}\0".encode("utf-8"))
        env["QIDONG_EXPERT_PROFILE"] = str(state / (fingerprint.hexdigest() + ".hot"))
        print("[G] Hot experts: found a local profile. The engine will validate it on load." if Path(env["QIDONG_EXPERT_PROFILE"]).is_file()
              else "[G] Hot experts: learning. Generate a reply, then unload with U to save.", flush=True)
    return args, env


@lru_cache(maxsize=1)
def _drawing_lock_api():
    import ctypes
    from ctypes import wintypes as wt

    class Overlapped(ctypes.Structure):
        _fields_ = [("internal", ctypes.c_size_t), ("internal_high", ctypes.c_size_t),
                    ("offset", wt.DWORD), ("offset_high", wt.DWORD), ("event", wt.HANDLE)]

    win = ctypes.WinDLL("kernel32", use_last_error=True)
    win.LockFileEx.argtypes = (wt.HANDLE, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD,
                               ctypes.POINTER(Overlapped))
    return win.LockFileEx, Overlapped


async def wait_for_drawing(disconnected=None):
    """Wait before opening the backend connection so drawing doesn't consume its read timeout."""
    if os.name != "nt" or os.environ.get("QIDONG_GPU_HANDOFF") != "1":
        return True
    import asyncio
    import ctypes
    import msvcrt
    default = Path(os.environ["LOCALAPPDATA"]) / "qidong" / "gpu-handoff" / "gpu.lock"
    path = Path(os.environ.get("QIDONG_GPU_LEASE", default)).with_suffix(".drawing")
    try:
        f = path.open("r+b")
    except FileNotFoundError:
        return True
    with f:
        # Status checks share the byte. Only ComfyUI's exclusive lock is drawing intent.
        # An exclusive probe here could look like a pending drawing to the native queue.
        handle = msvcrt.get_osfhandle(f.fileno())
        lock_file, overlapped = _drawing_lock_api()
        at = overlapped()
        while True:
            if lock_file(handle, 1, 0, 1, 0, ctypes.byref(at)):  # FAIL_IMMEDIATELY, shared
                return True  # Closing f releases this byte lock.
            error = ctypes.get_last_error()
            if error != 33:  # ERROR_LOCK_VIOLATION
                raise ctypes.WinError(error)
            if disconnected and await disconnected():
                return False
            await asyncio.sleep(0.25)

def idle_event_name(port):
    user_dir = os.path.normcase(str(Path(os.environ["LOCALAPPDATA"]).resolve()))
    account = hashlib.sha256(user_dir.encode("utf-8")).hexdigest()[:16]
    return rf"Local\qidong_idle_{account}_{int(port)}"


def request_idle(event_name):
    """Signal the existing engine. Opening the event cannot start or wake it."""
    import ctypes
    from ctypes import wintypes as wt
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenEventW.argtypes = (wt.DWORD, wt.BOOL, wt.LPCWSTR)
    kernel.OpenEventW.restype = wt.HANDLE
    kernel.SetEvent.argtypes = (wt.HANDLE,)
    kernel.CloseHandle.argtypes = (wt.HANDLE,)
    handle = kernel.OpenEventW(0x0002, False, event_name)  # EVENT_MODIFY_STATE
    if not handle:
        error = ctypes.get_last_error()
        if error == 2:
            return False
        raise ctypes.WinError(error)
    try:
        if not kernel.SetEvent(handle):
            raise ctypes.WinError(ctypes.get_last_error())
        return True
    finally:
        kernel.CloseHandle(handle)


def watch_idle_key(proc, event_name):
    import msvcrt
    import sys
    import threading
    import subprocess
    if sys.stdin is None or not sys.stdin.isatty():
        return

    def listen():
        import time
        drawing = None
        last_c = float("-inf")
        while proc.poll() is None:
            if msvcrt.kbhit():
                key = msvcrt.getwch()
                if key in ("\x00", "\xe0"):
                    msvcrt.getwch()  # Discard the second byte of a function key.
                elif key.lower() == "c":
                    # Keep listening for U while the drawing service imports nodes.
                    now = time.monotonic()
                    repeat = now - last_c < 2
                    last_c = now
                    if not repeat and (drawing is None or drawing.poll() is not None):
                        launcher = Path(__file__).resolve().with_name("comfy_launcher.py")
                        try:
                            drawing = subprocess.Popen([sys.executable, str(launcher)],
                                                       cwd=launcher.parent, stdin=subprocess.DEVNULL)
                        except OSError as error:
                            print(f"[绘图] 启动失败：{error}", flush=True)
                elif key.lower() == "u" and event_name:
                    if request_idle(event_name):
                        print("[绘图联动] 已请求卸载语言模型，正在生成的回复会先完成。", flush=True)
                    else:
                        print("[绘图联动] 引擎正在初始化或已退出。", flush=True)
            try:
                proc.wait(timeout=0.25)
                return
            except subprocess.TimeoutExpired:
                pass
    threading.Thread(target=listen, name="qidong-idle-key", daemon=True).start()


if __name__ == "__main__":
    raise SystemExit(main())
