"""Open the local ComfyUI installation from either qidong launcher (Windows)."""
import http.client
import json
import msvcrt
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

# Embedded Python with a ._pth file omits the script directory from sys.path.
BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

DRAW_PORT = 8188
DRAW_URL = f"http://127.0.0.1:{DRAW_PORT}/"
WORKSPACE = "/workspace.html"
STATE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "qidong"


def get_local(port, path, limit, timeout=1.2):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        if response.status == 200:
            return response.read(limit)
    except (OSError, http.client.HTTPException):
        pass
    finally:
        conn.close()
    return b""


def ready():
    try:
        data = json.loads(get_local(DRAW_PORT, "/system_stats", 262144))
        return (isinstance(data, dict) and isinstance(data.get("devices"), list)
                and isinstance(data.get("system"), dict)
                and "comfyui_version" in data["system"])
    except (ValueError, UnicodeError):
        return False


def open_page():
    marker = b'<meta name="application-name" content="qidong-workspace">'
    page = get_local(8080, WORKSPACE, 512, timeout=0.6)
    url = "http://127.0.0.1:8080" + WORKSPACE + "#draw" if marker in page else DRAW_URL
    print(f"ComfyUI 已就绪：{url}", flush=True)
    try:
        os.startfile(url)
    except OSError:
        print("未能自动打开浏览器，请复制上方网址。", flush=True)


def portable_root():
    configured = os.environ.get("COMFYUI_HOME")
    candidates = [Path(configured)] if configured else [
        BASE_DIR / "ComfyUI_windows_portable"]
    for root in candidates:
        if (root / "python_embeded/python.exe").is_file() and (root / "ComfyUI/main.py").is_file():
            return root.resolve()
    raise RuntimeError("未找到 ComfyUI 便携版。请将 COMFYUI_HOME 指向包含 python_embeded 和 ComfyUI 的目录。")


def starting(root):
    # Manual starts can spend time importing custom nodes before binding a port.
    try:
        import psutil
    except ImportError:
        return None
    main = root / "ComfyUI/main.py"
    for proc in psutil.process_iter(["name"]):
        if (proc.info["name"] or "").lower() not in ("python.exe", "pythonw.exe"):
            continue
        try:
            argv = proc.cmdline()[1:]
            if "--port" in argv and argv[argv.index("--port") + 1] != str(DRAW_PORT):
                continue
            if any(v.startswith("--port=") and v != f"--port={DRAW_PORT}" for v in argv):
                continue
            for arg in argv:
                path = Path(arg)
                if path.name.lower() == "main.py" and (Path(proc.cwd()) / path).resolve() == main:
                    return proc
        except (psutil.Error, OSError, IndexError):
            continue
    return None


def start_server(root, log_path):
    env = os.environ.copy()
    # A previous language-only session must not disable this independent drawing worker.
    env.pop("QIDONG_GPU_HANDOFF", None)
    if env.get("QIDONG_DRAW_PATH"):
        env["PATH"] = env.pop("QIDONG_DRAW_PATH")
    affinity = env.pop("QIDONG_DRAW_AFFINITY", "")
    if affinity:
        try:
            from ai_cpu_policy import CURRENT, set_mask
            restored = set_mask(CURRENT, int(affinity))
        except (ImportError, OSError, ValueError, OverflowError) as error:
            print(f"[绘图] 无法恢复原 CPU 范围（{error}），将沿用当前范围。")
        else:
            if not restored:
                print("未能恢复原 CPU 范围，绘图将沿用当前范围。")
    env["PYTHONUTF8"] = "1"
    args = [root / "python_embeded/python.exe", "-s", "ComfyUI/main.py",
            "--windows-standalone-build", "--disable-auto-launch", "--listen", "127.0.0.1",
            "--port", str(DRAW_PORT)]
    with log_path.open("wb") as log:
        return subprocess.Popen(args, cwd=root, env=env, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT,
                                creationflags=subprocess.CREATE_NO_WINDOW)


def launch():
    if ready():
        open_page()
        return
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / "comfyui-start.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            print("另一份 qidong 正在启动绘图，就绪后会自动打开网页。")
            return
        if ready():
            open_page()
            return
        root = portable_root()
        existing = starting(root)
        child = None
        log_path = STATE / "comfyui.log"
        if existing is None:
            with socket.socket() as probe:
                probe.settimeout(0.5)
                if probe.connect_ex(("127.0.0.1", DRAW_PORT)) == 0:
                    raise RuntimeError(f"本机 {DRAW_PORT} 端口已有服务，但未收到 ComfyUI 的状态响应。")
            child = start_server(root, log_path)
            print(f"正在启动 ComfyUI（PID {child.pid}），日志：{log_path}", flush=True)
        else:
            print(f"ComfyUI（PID {existing.pid}）正在启动，等待网页就绪……", flush=True)
        started = time.monotonic()
        deadline = started + 180
        next_update = started + 10
        while time.monotonic() < deadline:
            if ready():
                open_page()
                return
            if child is not None and child.poll() is not None:
                raise RuntimeError(f"ComfyUI 已退出（代码 {child.returncode}），请查看 {log_path}")
            if existing is not None and not existing.is_running():
                raise RuntimeError("刚才启动的 ComfyUI 已退出，请查看它的启动日志。")
            now = time.monotonic()
            if now >= next_update:
                print(f"[绘图] 已等待 {int(now - started)} 秒，仍在等待 ComfyUI 就绪。", flush=True)
                next_update = now + 15
            time.sleep(0.65)
        detail = f"启动日志：{log_path}" if child else "请查看原 ComfyUI 的启动窗口。"
        raise RuntimeError(f"等待 ComfyUI 就绪超时。可稍后再次选择 C。{detail}")


if __name__ == "__main__":
    try:
        launch()
    except (OSError, RuntimeError) as error:
        print(f"[绘图] {error}")
        sys.exit(1)
