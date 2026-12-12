# -*- coding: utf-8 -*-
"""
Memory & VRAM Optimizer (Multi-Session PID-Isolated Edition)
- Suspends Wallpaper Engine playback during inference to free VRAM/GPU render load
- Trims background process working sets via Win32 EmptyWorkingSet
- Optional foreground game detection & exemption (Steam / Windows GameConfigStore)
- Cleans user-configured background apps (cleanup_apps.txt) in Mode [2] and
  automatically relaunches closed standalone apps on session exit
- Triggers a CUDA allocation pulse on NVIDIA GPUs (skipped when a game is exempted)
- Per-window PID-isolated state files (.optimizer_state.<pid>.json) & detached
  guardian so closing [X] or Ctrl+C only cleans up this window's child processes
  and restores wallpaper/apps safely without touching other running sessions
"""

import csv
import ctypes
from ctypes import wintypes
import fnmatch
import glob
import io
import json
import os
import re
import subprocess
import sys
import time
import winreg
from pathlib import Path
from typing import Dict, List, Optional, Tuple

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259

TARGET_DIR = os.path.dirname(os.path.abspath(__file__))
if TARGET_DIR not in sys.path:
    sys.path.insert(0, TARGET_DIR)

CLEANUP_APPS_FILE = os.path.join(TARGET_DIR, "cleanup_apps.txt")
VIRTUAL_GPU_KEYWORDS = (
    "microsoft basic", "remote", "virtual", "vmware", "hyper-v",
    "parsec", "oray", "sunlogin", "spacedesk", "gameviewer", "idd",
)
NON_RELAUNCHABLE_HELPERS = {
    "steamwebhelper.exe",
    "epicwebhelper.exe",
}


def get_state_file(pid: int) -> str:
    return os.path.join(TARGET_DIR, f".optimizer_state.{pid}.json")


def find_child_pids(parent_pid: int, target_name: str = "llama-server.exe", *other_names: str) -> List[int]:
    """Find child PIDs owned strictly by parent_pid to avoid killing unrelated instances."""
    names = {name.lower() for name in (target_name, *other_names)}
    TH32CS_SNAPPROCESS = 0x00000002
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    k32 = ctypes.windll.kernel32
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == INVALID_HANDLE_VALUE or not snap:
        return []
    pids = []
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if k32.Process32FirstW(snap, ctypes.byref(pe)):
            while True:
                if int(pe.th32ParentProcessID) == int(parent_pid) and pe.szExeFile.lower() in names:
                    pids.append(int(pe.th32ProcessID))
                if not k32.Process32NextW(snap, ctypes.byref(pe)):
                    break
    finally:
        k32.CloseHandle(snap)
    return pids


def _detect_console_encoding():
    try:
        cp = ctypes.windll.kernel32.GetConsoleOutputCP()
        if cp == 936:
            return "gbk"
        if cp == 65001:
            return "utf-8"
        if cp > 0:
            return f"cp{cp}"
    except Exception:
        pass
    return getattr(sys.stdout, "encoding", None) or "utf-8"


_CONSOLE_ENC = _detect_console_encoding()


def _bat_write(text: str) -> None:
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
        ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def get_ram_info():
    stat = MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
    total_gb = round(stat.ullTotalPhys / (1024**3), 1)
    avail_gb = round(stat.ullAvailPhys / (1024**3), 1)
    used_gb = round(total_gb - avail_gb, 1)
    return total_gb, avail_gb, used_gb


def _detect_non_nvidia_vram():
    """Read dedicated VRAM (GB) for AMD/Intel GPUs from Windows Display Adapter registry."""
    base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    best_gb = 0.0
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
                        if any(k in str(desc).lower() for k in VIRTUAL_GPU_KEYWORDS):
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
                except OSError:
                    continue
    except Exception:
        pass
    if best_gb >= 1.0:
        used_gb = round(min(1.2, best_gb * 0.15), 1)
        free_gb = round(max(0.5, best_gb - used_gb), 1)
        return best_gb, free_gb, used_gb
    return 0.0, 0.0, 0.0


def get_vram_info():
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.total,memory.used,memory.free", "--format=csv,noheader,nounits"],
            encoding="utf-8",
            errors="ignore",
            timeout=2,
            creationflags=0x08000000 if sys.platform == "win32" else 0,
        )
        line = out.strip().splitlines()[0]
        parts = [float(x.strip()) for x in line.split(",")]
        total_gb = round(parts[0] / 1024.0, 1)
        used_gb = round(parts[1] / 1024.0, 1)
        free_gb = round(parts[2] / 1024.0, 1)
        return total_gb, free_gb, used_gb
    except Exception:
        return _detect_non_nvidia_vram()


def load_cleanup_targets():
    """Load background process names/patterns from cleanup_apps.txt."""
    if os.path.exists(CLEANUP_APPS_FILE):
        targets = []
        try:
            with open(CLEANUP_APPS_FILE, "r", encoding="utf-8", errors="ignore") as f:
                for raw in f:
                    line = raw.strip()
                    if not line or line.startswith("#"):
                        continue
                    targets.append(line)
            return targets
        except Exception:
            pass
    return ["steamwebhelper.exe"]


def is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    kernel32 = ctypes.windll.kernel32
    h_proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h_proc:
        return False
    exit_code = wintypes.DWORD()
    try:
        if kernel32.GetExitCodeProcess(h_proc, ctypes.byref(exit_code)):
            return exit_code.value == STILL_ACTIVE
        return False
    finally:
        kernel32.CloseHandle(h_proc)


def _iter_other_alive_states(exclude_pid: int):
    pattern = os.path.join(TARGET_DIR, ".optimizer_state.*.json")
    for path in glob.glob(pattern):
        base = os.path.basename(path)
        parts = base.split(".")
        if len(parts) != 4:
            continue
        try:
            pid = int(parts[2])
        except ValueError:
            continue
        if pid == exclude_pid:
            continue
        if not is_pid_alive(pid):
            try:
                os.remove(path)
            except Exception:
                pass
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                yield pid, json.load(f)
        except Exception:
            continue


def has_other_session_with_killed_app(exclude_pid: int, proc_name: str) -> bool:
    target = proc_name.lower()
    for _, st in _iter_other_alive_states(exclude_pid):
        for app in st.get("killed_apps") or []:
            if str(app.get("name", "")).lower() == target:
                return True
    return False


def has_other_paused_session(exclude_pid: int) -> bool:
    for _, st in _iter_other_alive_states(exclude_pid):
        if st.get("wp_paused"):
            return True
    return False


def register_child_pid(child_pid: int, parent_pid: Optional[int] = None) -> bool:
    stamp = _child_process(child_pid)
    if not stamp:
        return False
    ppid = parent_pid if parent_pid is not None else os.getppid()
    state_file = get_state_file(ppid)
    had_state = os.path.exists(state_file)
    state = {"pid": ppid, "wp_paused": False, "wp_path": None, "killed_apps": [], "child_pids": [], "mode": "none", "time": time.time()}
    if had_state:
        try:
            with open(state_file, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                state.update(loaded)
        except (ValueError, OSError):
            return False
    children = _recorded_children(state)
    children[child_pid] = stamp
    state["child_pids"] = list(children)
    state["child_stamps"] = {str(pid): value for pid, value in children.items()}
    _save_state(state_file, state)
    if not had_state:
        start_guardian(ppid, "none")
    return True


def is_process_running(process_name: str) -> bool:
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", f"IMAGENAME eq {process_name}", "/FO", "CSV"],
            encoding="utf-8",
            errors="ignore",
            timeout=3,
            creationflags=0x08000000 if sys.platform == "win32" else 0,
        )
        return process_name.lower() in out.lower()
    except Exception:
        return False


def get_process_path(pid: int) -> str:
    kernel32 = ctypes.windll.kernel32
    h_proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h_proc:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h_proc, 0, buf, ctypes.byref(size)):
            return buf.value
        return ""
    finally:
        kernel32.CloseHandle(h_proc)


def is_wallpaper_running() -> bool:
    return is_process_running("wallpaper64.exe") or is_process_running("wallpaper32.exe")


def find_wallpaper_engine() -> str:
    try:
        out = subprocess.check_output(
            ["tasklist", "/FO", "CSV", "/NH"],
            encoding="utf-8",
            errors="ignore",
            timeout=3,
            creationflags=0x08000000 if sys.platform == "win32" else 0,
        )
        reader = csv.reader(io.StringIO(out))
        for row in reader:
            if len(row) >= 2 and row[0].lower() in ("wallpaper64.exe", "wallpaper32.exe"):
                path = get_process_path(int(row[1]))
                if path and os.path.exists(path):
                    return path
    except Exception:
        pass

    steam_paths = []
    for key_path in (r"SOFTWARE\WOW6432Node\Valve\Steam", r"SOFTWARE\Valve\Steam"):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as k:
                val, _ = winreg.QueryValueEx(k, "InstallPath")
                if val and os.path.exists(val):
                    steam_paths.append(val)
        except Exception:
            pass
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            val, _ = winreg.QueryValueEx(k, "SteamPath")
            if val and os.path.exists(val):
                steam_paths.append(val.replace("/", "\\"))
    except Exception:
        pass

    lib_folders = set(steam_paths)
    for sp in steam_paths:
        vdf_path = os.path.join(sp, "steamapps", "libraryfolders.vdf")
        if os.path.exists(vdf_path):
            try:
                with open(vdf_path, "r", encoding="utf-8", errors="ignore") as f:
                    for m in re.findall(r'"path"\s+"([^"]+)"', f.read()):
                        lib_folders.add(m.replace("\\\\", "\\"))
            except Exception:
                pass

    for drive in ("C:", "D:", "E:", "F:", "G:"):
        lib_folders.add(os.path.join(drive, "\\Program Files (x86)\\Steam"))
        lib_folders.add(os.path.join(drive, "\\SteamLibrary"))
        lib_folders.add(os.path.join(drive, "\\Steam"))

    for lf in lib_folders:
        for exe in ("wallpaper64.exe", "wallpaper32.exe"):
            cand = os.path.join(lf, "steamapps", "common", "wallpaper_engine", exe)
            if os.path.exists(cand):
                return cand
    return ""


def pause_wallpaper_engine() -> Optional[str]:
    wp_path = find_wallpaper_engine()
    if not wp_path or not os.path.exists(wp_path):
        return None
    if is_wallpaper_running():
        wp_dir = os.path.dirname(wp_path)
        try:
            p = subprocess.Popen(
                [wp_path, "-control", "pause"],
                cwd=wp_dir,
                creationflags=0x08000000,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
            )
            try:
                status = p.wait(timeout=8)
            except subprocess.TimeoutExpired:
                try:
                    p.kill()
                except Exception:
                    pass
                return None
            return wp_path if status == 0 else None
        except Exception:
            pass
    return None


def _launch_detached_app(exe_path: str) -> None:
    DETACHED_PROCESS = 0x00000008
    CREATE_NEW_PROCESS_GROUP = 0x00000200
    CREATE_BREAKAWAY_FROM_JOB = 0x01000000
    last_err = None
    for flags in (
        DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB,
        DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
    ):
        try:
            subprocess.Popen(
                [exe_path],
                cwd=os.path.dirname(exe_path),
                creationflags=flags,
                close_fds=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
            )
            return
        except Exception as exc:
            last_err = exc
    if last_err is not None:
        raise last_err


def resume_wallpaper_engine(wp_path=None) -> bool:
    if not wp_path or not os.path.exists(wp_path):
        wp_path = find_wallpaper_engine()
    if not wp_path or not os.path.exists(wp_path):
        return False

    wp_dir = os.path.dirname(wp_path)
    try:
        if is_wallpaper_running():
            p = subprocess.Popen(
                [wp_path, "-control", "play"],
                cwd=wp_dir,
                creationflags=0x08000000,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
            )
            timed_out = False
            status = -1
            try:
                status = p.wait(timeout=8)
            except subprocess.TimeoutExpired:
                timed_out = True
                try:
                    p.kill()
                except Exception:
                    pass
            time.sleep(0.5)
            if is_wallpaper_running():
                return (not timed_out) and (status == 0)

        _launch_detached_app(wp_path)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            time.sleep(0.5)
            if is_wallpaper_running():
                time.sleep(1.0)
                return is_wallpaper_running()
        return False
    except Exception:
        return False


def registered_game(path: str) -> bool:
    """Detect whether an executable belongs to an active Steam game or Windows GameConfigStore."""
    exe = Path(path)
    for common in exe.parents:
        if common.name.lower() == "common" and common.parent.name.lower() == "steamapps":
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as steam:
                    app_id = int(winreg.QueryValueEx(steam, "RunningAppID")[0])
                manifest = common.parent / f"appmanifest_{app_id}.acf"
                match = re.search(r'^\s*"installdir"\s+"([^"]+)"', manifest.read_text(encoding="utf-8-sig"), re.M)
                if match and exe.is_relative_to(common / match[1]):
                    return True
            except (OSError, ValueError):
                pass
            break
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"System\GameConfigStore\Children") as games:
            for i in range(winreg.QueryInfoKey(games)[0]):
                try:
                    with winreg.OpenKey(games, winreg.EnumKey(games, i)) as game:
                        saved = winreg.QueryValueEx(game, "MatchedExeFullPath")[0]
                        if os.path.normcase(saved) == os.path.normcase(path):
                            return True
                except OSError:
                    continue
    except OSError:
        pass
    return False


def edge_window_pids():
    """Record Edge browser window PIDs (including minimized windows) before optimization."""
    from ai_cpu_policy import api, user, window_pid, class_name
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    enum_windows = api(user, "EnumWindows", wintypes.BOOL, callback, wintypes.LPARAM)
    visible = api(user, "IsWindowVisible", wintypes.BOOL, wintypes.HWND)
    get_window = api(user, "GetWindow", wintypes.HWND, wintypes.HWND, wintypes.UINT)
    pids = set()

    @callback
    def collect(hwnd, _):
        if visible(hwnd) and not get_window(hwnd, 4):  # GW_OWNER
            cls = ctypes.create_unicode_buffer(256)
            class_name(hwnd, cls, len(cls))
            if cls.value == "Chrome_WidgetWin_1":
                pid = wintypes.DWORD()
                window_pid(hwnd, ctypes.byref(pid))
                pids.add(pid.value)
        return True

    return pids if enum_windows(collect, 0) else set()


def foreground_game():
    """Detect a running game immediately behind the launcher console window."""
    from ai_cpu_policy import api, user, foreground, window_pid, class_name
    next_window = api(user, "GetWindow", wintypes.HWND, wintypes.HWND, wintypes.UINT)
    visible = api(user, "IsWindowVisible", wintypes.BOOL, wintypes.HWND)
    minimized = api(user, "IsIconic", wintypes.BOOL, wintypes.HWND)
    style = api(user, "GetWindowLongW", wintypes.LONG, wintypes.HWND, ctypes.c_int)
    hwnd = foreground()
    seen = set()
    while hwnd and hwnd not in seen:
        seen.add(hwnd)
        if visible(hwnd) and not minimized(hwnd) and not (style(hwnd, -20) & 0x80):
            cls = ctypes.create_unicode_buffer(256)
            class_name(hwnd, cls, len(cls))
            if cls.value not in {
                "ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS",
                "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
            }:
                pid = wintypes.DWORD()
                window_pid(hwnd, ctypes.byref(pid))
                path = get_process_path(pid.value)
                if path and registered_game(path):
                    return pid.value, path
                return None
        hwnd = next_window(hwnd, 2)  # GW_HWNDNEXT
    return None


def process_tree_snapshot(root=None):
    from ai_cpu_policy import snapshot, entries, Entry, first, next_entry, close
    snap = snapshot(2, 0)
    if snap == ctypes.c_void_p(-1).value:
        raise ctypes.WinError()
    children = {}
    names = {}
    try:
        for entry in entries(snap, Entry, first, next_entry):
            children.setdefault(entry.parent, []).append(entry.pid)
            names[entry.pid] = entry.exe.lower()
    finally:
        close(snap)
    pending = [root] if root else []
    protected = set()
    while pending:
        pid = pending.pop()
        if pid not in protected:
            protected.add(pid)
            pending.extend(children.get(pid, ()))
    return protected, names


def choose_game_exception():
    try:
        game = foreground_game()
    except Exception:
        return None
    if not game:
        return None
    pid, path = game
    _bat_write(
        f"\nDetected active foreground game: {os.path.basename(path)}.\n"
        "Exempt this game and its child processes from memory/VRAM optimization?\n"
        "  [1] Exempt game (Recommended)  [2] Optimize normally  [0] Back to cleanup menu\n"
    )
    while True:
        _bat_write("Select option: ")
        try:
            choice = input().strip()
        except (EOFError, KeyboardInterrupt):
            raise SystemExit(10)
        if choice in ("", "1"):
            if os.path.normcase(get_process_path(pid)) != os.path.normcase(path):
                return None
            return pid
        if choice == "2":
            return None
        if choice == "0":
            raise SystemExit(10)


def trim_all_process_working_sets(skip_wallpaper: bool = False, protected_pids=()):
    kernel32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    PROCESS_QUERY_INFORMATION = 0x0400
    PROCESS_SET_QUOTA = 0x0100

    protected = {
        "system", "idle", "csrss.exe", "smss.exe", "lsass.exe",
        "services.exe", "wininit.exe", "explorer.exe", "dwm.exe",
        "wallpaperui.exe", "wallpaperservice64.exe",
    }
    if skip_wallpaper:
        protected.update({"wallpaper64.exe", "wallpaper32.exe"})

    trimmed_count = 0
    try:
        out = subprocess.check_output(
            ["tasklist", "/FO", "CSV", "/NH"],
            encoding="utf-8",
            errors="ignore",
            timeout=5,
            creationflags=0x08000000 if sys.platform == "win32" else 0,
        )
        reader = csv.reader(io.StringIO(out))
        for row in reader:
            if len(row) >= 2:
                name = row[0].lower()
                try:
                    pid = int(row[1])
                except Exception:
                    continue
                if pid <= 4 or name in protected or pid in protected_pids:
                    continue
                h_proc = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_SET_QUOTA, False, pid)
                if h_proc:
                    try:
                        if psapi.EmptyWorkingSet(h_proc):
                            trimmed_count += 1
                    except Exception:
                        pass
                    finally:
                        kernel32.CloseHandle(h_proc)
    except Exception:
        pass
    return trimmed_count


def trigger_cuda_vram_pulse():
    try:
        cuda = ctypes.windll.nvcuda
        if cuda.cuInit(0) != 0:
            return False
        p_dev = ctypes.c_int()
        if cuda.cuDeviceGet(ctypes.byref(p_dev), 0) != 0:
            return False
        p_ctx = ctypes.c_void_p()
        if cuda.cuCtxCreate_v2(ctypes.byref(p_ctx), 0, p_dev.value) != 0:
            return False

        free_m = ctypes.c_size_t()
        total_m = ctypes.c_size_t()
        if cuda.cuMemGetInfo_v2(ctypes.byref(free_m), ctypes.byref(total_m)) == 0:
            alloc_bytes = int(free_m.value * 0.90)
            if alloc_bytes > 512 * 1024 * 1024:
                p_mem = ctypes.c_ulonglong()
                if cuda.cuMemAlloc_v2(ctypes.byref(p_mem), ctypes.c_size_t(alloc_bytes)) == 0:
                    time.sleep(0.2)
                    cuda.cuMemFree_v2(p_mem)
        cuda.cuCtxDestroy_v2(p_ctx)
        return True
    except Exception:
        return False


def print_menu_banner(model_name=None, model_size=None):
    ram_tot, ram_avail, ram_used = get_ram_info()
    vram_tot, vram_free, vram_used = get_vram_info()
    wp_path = find_wallpaper_engine()
    wp_running = is_wallpaper_running()
    if wp_path and wp_running:
        wp_desc = "Wallpaper Engine running (Mode 1/2 auto-pauses & restores on exit)"
    elif wp_path:
        wp_desc = "Wallpaper Engine installed (currently not running)"
    else:
        wp_desc = "Not detected"

    r1_min = max(3.0, round(ram_used * 0.55, 1))
    r1_max = max(r1_min + 1.5, round(ram_used * 0.85, 1))
    v1_min = 0.6 if (wp_path and wp_running) else 0.3
    v1_max = round(min(vram_used * 0.75, 1.5), 1)

    r2_min = round(r1_min + 1.2, 1)
    r2_max = round(r1_max + 2.0, 1)
    v2_min = round(v1_min + 0.3, 1)
    v2_max = round(v1_max + 0.5, 1)

    r3_min = round(r1_min * 0.85, 1)
    r3_max = round(r1_max * 0.9, 1)

    vram_line = (
        f"  - GPU VRAM   : Total {vram_tot:.1f} GB | Free {vram_free:.1f} GB (In Use: {vram_used:.1f} GB)"
        if vram_tot > 0.1
        else "  - GPU VRAM   : No dedicated GPU detected (CPU-only mode)"
    )

    lines = [
        "============================================================",
        "               Memory & VRAM Deep Optimizer",
        "============================================================",
    ]
    if model_name:
        clean_name = model_name.strip("\"' ")
        clean_size = model_size.strip("\"' ") if model_size else ""
        size_str = f" ({clean_size})" if clean_size else ""
        lines.append(f" Selected Model: {clean_name}{size_str}")
        lines.append("------------------------------------------------------------")

    lines.extend([
        " Current System Hardware Status:",
        f"  - System RAM : Total {ram_tot:.1f} GB | Free {ram_avail:.1f} GB (In Use: {ram_used:.1f} GB)",
        vram_line,
        f"  - Live BG    : {wp_desc}",
        "------------------------------------------------------------",
        " Reclaim background RAM & VRAM before calculating model layers?",
        " (Freed memory directly unlocks more GPU layers and larger context)",
        "",
        f" [1] Fast Deep Cleanup (Recommended)   [Est. Freed: RAM +{r1_min}~{r1_max} GB | VRAM +{v1_min}~{v1_max} GB]",
        "     * Pause Wallpaper Engine + Trim background working sets + CUDA VRAM pulse",
        f" [2] Aggressive Extreme Cleanup        [Est. Freed: RAM +{r2_min}~{r2_max} GB | VRAM +{v2_min}~{v2_max} GB]",
        "     * Everything in [1] + close running apps from cleanup_apps.txt (auto-relaunches on exit)",
        f" [3] Gentle RAM-Only Trim              [Est. Freed: RAM +{r3_min}~{r3_max} GB | VRAM +0 GB]",
        "     * Trim system working sets only; keep VRAM and wallpapers untouched",
        " [4] Skip Cleanup (As-Is Launch)       [Freed: RAM +0 GB | VRAM +0 GB]",
        "     * Leave background apps untouched and budget conservatively",
        "------------------------------------------------------------",
        " [0] Back to model selection",
        "============================================================",
    ])
    _bat_write("\n".join(lines) + "\n")


def start_guardian(parent_pid: int, wp_path: str):
    if not parent_pid or not wp_path:
        return
    python_exe = sys.executable
    script_path = os.path.abspath(__file__)
    CREATE_NO_WINDOW = 0x08000000
    DETACHED_PROCESS = 0x00000008
    CREATE_NEW_PROCESS_GROUP = 0x00000200
    CREATE_BREAKAWAY_FROM_JOB = 0x01000000
    for flags in (
        CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB,
        CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
    ):
        try:
            subprocess.Popen(
                [python_exe, script_path, "--guardian", str(parent_pid), wp_path],
                creationflags=flags,
                close_fds=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
            )
            break
        except Exception:
            continue


def restore_killed_apps(killed_apps: List[Dict], exclude_pid: int) -> Tuple[List[str], List[str]]:
    """Automatically relaunch standalone apps closed in Mode [2]."""
    restored = []
    failed = []
    seen = set()
    for item in killed_apps or []:
        name = str(item.get("name") or "").strip()
        exe_path = str(item.get("path") or "").strip()
        if not name or not exe_path:
            continue
        key = name.lower()
        if key in seen or key in NON_RELAUNCHABLE_HELPERS:
            continue
        seen.add(key)
        if has_other_session_with_killed_app(exclude_pid, name):
            continue
        if is_process_running(name):
            continue
        if not os.path.exists(exe_path):
            failed.append(name)
            continue
        try:
            _launch_detached_app(exe_path)
            restored.append(name)
        except Exception:
            failed.append(name)
    return restored, failed


def _child_process(pid, expected=None, legacy=False):
    if not isinstance(pid, int) or pid <= 0 or pid == os.getpid():
        return None
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.OpenProcess.restype = wintypes.HANDLE
    query = PROCESS_QUERY_LIMITED_INFORMATION
    stopping = expected is not None or legacy
    handle = api.OpenProcess(query | (0x100001 if stopping else 0), False, pid)
    if not handle:
        return None
    handle = wintypes.HANDLE(handle)
    try:
        times = (wintypes.FILETIME * 4)()
        if not api.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return None
        stamp = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        if not stopping:
            return stamp
        if legacy:
            # A window opened before the upgrade has no timestamp. Only accept
            # the exact local server command from that version of the launcher.
            try:
                import psutil
                args = psutil.Process(pid).cmdline()
            except ImportError:
                return None
            except (psutil.Error, OSError):
                return None
            if list(map(os.path.normcase, args)) != list(map(os.path.normcase, [
                    sys.executable, os.path.join(TARGET_DIR, "server_core.py")])):
                return None
        elif not expected or stamp != expected:
            return None
        if api.TerminateProcess(handle, 1):
            api.WaitForSingleObject(handle, 2000)
            return stamp
        return None
    finally:
        api.CloseHandle(handle)


def _cleanup_registered_children(children):
    for pid, stamp in children.items():
        _child_process(pid, expected=stamp, legacy=stamp is None)


def _recorded_children(state):
    stamps = state.get("child_stamps") or {}
    return {int(pid): stamps.get(str(pid)) for pid in state.get("child_pids", [])
            if str(pid).isdigit()}


def _save_state(path, state):
    # Guardians can read this file while the launcher is still updating it.
    import tempfile
    tmp = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=TARGET_DIR,
                                         delete=False, suffix=".tmp") as out:
            tmp = out.name
            json.dump(state, out, ensure_ascii=False)
        os.replace(tmp, path)
    finally:
        if tmp and os.path.exists(tmp):
            os.remove(tmp)


def run_guardian(parent_pid: int, wp_path: str):
    """Restore this session after the parent exits, checking each child creation time."""
    state_file = get_state_file(parent_pid)
    tracked_pids = {}

    while True:
        time.sleep(1.0)

        if not os.path.exists(state_file):
            break

        for cpid in find_child_pids(parent_pid, "llama-server.exe", "llama-server-idle.exe"):
            if cpid not in tracked_pids:
                stamp = _child_process(cpid)
                if stamp:
                    tracked_pids[cpid] = stamp

        if not is_pid_alive(parent_pid):
            st = {}
            try:
                with open(state_file, "r", encoding="utf-8") as f:
                    st = json.load(f)
            except Exception:
                pass

            tracked_pids.update(_recorded_children(st))

            for _ in range(3):
                tracked_pids = {p: t for p, t in tracked_pids.items() if is_pid_alive(p)}
                if not tracked_pids:
                    break
                time.sleep(1.0)

            _cleanup_registered_children(tracked_pids)

            wp_paused = bool(st.get("wp_paused"))
            killed_apps = st.get("killed_apps") or []
            try:
                if os.path.exists(state_file):
                    os.remove(state_file)
            except Exception:
                pass

            eff_wp = st.get("wp_path") or (wp_path if wp_path != "none" else None)
            if wp_paused and eff_wp and not has_other_paused_session(parent_pid):
                resume_wallpaper_engine(eff_wp)

            if killed_apps:
                restore_killed_apps(killed_apps, parent_pid)
            break


def run_optimization(mode, game_pid=None):
    protected, initial_names = process_tree_snapshot(game_pid) if (game_pid or mode == "2") else (set(), {})
    edge_windows = edge_window_pids() if "msedge.exe" in initial_names.values() else set()
    ram_tot, ram_avail_before, _ = get_ram_info()
    vram_tot, vram_free_before, _ = get_vram_info()

    parent_pid = os.getppid()
    state_file = get_state_file(parent_pid)
    wp_paused = False
    wp_path = None
    killed_apps: List[Dict] = []

    _bat_write("\n[Running VRAM & RAM deep optimization, please wait...]\n")

    def _write_state():
        previous = {}
        if os.path.exists(state_file):
            try:
                with open(state_file, "r", encoding="utf-8") as rf:
                    previous = json.load(rf)
            except Exception:
                pass
        state = {
            "pid": parent_pid,
            "wp_paused": wp_paused,
            "wp_path": wp_path,
            "killed_apps": killed_apps,
            "child_pids": previous.get("child_pids", []),
            "child_stamps": previous.get("child_stamps", {}),
            "mode": mode,
            "time": time.time(),
        }
        try:
            _save_state(state_file, state)
        except OSError as error:
            _bat_write(f"[Warning] Could not save session state. {error}\n")

    if mode in ("1", "2"):
        wp_path = pause_wallpaper_engine()
        if wp_path:
            wp_paused = True
            _bat_write("  [+] Paused Wallpaper Engine (freed resident GPU render & VRAM)\n")
            time.sleep(0.5)
        _write_state()
        start_guardian(parent_pid, wp_path or "none")
    else:
        _write_state()
        start_guardian(parent_pid, "none")

    if mode == "2":
        target_kills = load_cleanup_targets()
        if target_kills:
            _bat_write(f"  [*] Cleanup list (cleanup_apps.txt): {', '.join(target_kills)}\n")
        killed = set()
        relaunchable = set()
        for pattern in target_kills:
            pattern = pattern.lower()
            protected, current_names = process_tree_snapshot(game_pid)
            for pid, name in current_names.items():
                if pid in protected or initial_names.get(pid) != name or not fnmatch.fnmatchcase(name, pattern):
                    continue

                exe_path = None
                restore_window = (name != "msedge.exe") or (pid in edge_windows)
                if restore_window and name not in NON_RELAUNCHABLE_HELPERS and name not in relaunchable:
                    exe_path = get_process_path(pid)
                try:
                    result = subprocess.run(
                        ["taskkill", "/F", "/PID", str(pid)],
                        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=2,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    continue
                if result.returncode != 0:
                    continue

                killed.add(name)
                if exe_path:
                    killed_apps.append({"name": name, "path": exe_path})
                    relaunchable.add(name)
                    _write_state()
        if killed:
            relaunch_names = [a["name"] for a in killed_apps]
            suffix = f" (will auto-relaunch on exit: {', '.join(relaunch_names)})" if relaunch_names else ""
            _bat_write(f"  [+] Closed background apps: {', '.join(sorted(killed))}{suffix}\n")

    if game_pid:
        protected, _ = process_tree_snapshot(game_pid)
        _bat_write("  [*] Exempted foreground game & child processes; skipping global CUDA VRAM pulse.\n")
    trimmed = trim_all_process_working_sets(skip_wallpaper=(not wp_paused), protected_pids=protected)
    _bat_write(f"  [+] Compressed and trimmed working sets for {trimmed} background processes\n")

    if mode in ("1", "2") and not game_pid:
        if trigger_cuda_vram_pulse():
            _bat_write("  [+] Triggered CUDA VRAM allocation pulse to evict stale DirectX caches\n")

    time.sleep(0.5)
    _, ram_avail_after, _ = get_ram_info()
    _, vram_free_after, _ = get_vram_info()

    freed_ram = max(0.0, ram_avail_after - ram_avail_before)

    _bat_write("------------------------------------------------------------\n")
    _bat_write(f"[Done] Free System RAM : {ram_avail_after:.1f} GB (+{freed_ram:.1f} GB reclaimed)\n")
    _bat_write(f"       Free GPU VRAM   : {vram_free_after:.1f} GB / {vram_tot:.1f} GB\n")
    _bat_write("============================================================\n\n")


def restore() -> bool:
    parent_pid = os.getppid()
    state_file = get_state_file(parent_pid)
    wp_paused = False
    wp_path = None
    killed_apps: List[Dict] = []
    child_pids = {}
    if os.path.exists(state_file):
        try:
            with open(state_file, "r", encoding="utf-8") as f:
                state = json.load(f)
            wp_paused = bool(state.get("wp_paused"))
            wp_path = state.get("wp_path")
            killed_apps = state.get("killed_apps") or []
            child_pids = _recorded_children(state)
        except Exception:
            pass
        try:
            os.remove(state_file)
        except Exception:
            pass

    if child_pids:
        _cleanup_registered_children(child_pids)

    ok = True

    if wp_paused:
        if has_other_paused_session(parent_pid):
            _bat_write("[Info] Another model session is still active; deferring wallpaper restore.\n")
        else:
            if not wp_path:
                wp_path = find_wallpaper_engine()
            if wp_path and resume_wallpaper_engine(wp_path):
                _bat_write("[Info] Automatically resumed Wallpaper Engine playback.\n")
            else:
                _bat_write("[Warning] Could not automatically resume Wallpaper Engine; please check manually.\n")
                ok = False

    if killed_apps:
        restored, failed = restore_killed_apps(killed_apps, parent_pid)
        if restored:
            _bat_write(f"[Info] Automatically relaunched background apps: {', '.join(restored)}\n")
        if failed:
            _bat_write(f"[Warning] Could not automatically relaunch: {', '.join(failed)}\n")
            ok = False

    return ok


def _spawn_server_core():
    core_script = os.path.join(TARGET_DIR, "server_core.py")
    if not os.path.isfile(core_script):
        raise FileNotFoundError(core_script)
    with open(os.path.join(TARGET_DIR, "server_core.log"), "wb") as log:
        return subprocess.Popen([sys.executable, core_script], cwd=TARGET_DIR,
                                stdout=log, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)


def wait_server_core(timeout_sec=8.0, child=None):
    import http.client
    deadline = time.monotonic() + max(0.5, timeout_sec)
    while time.monotonic() < deadline:
        if child is not None and child.poll() is not None:
            return False
        conn = http.client.HTTPConnection("127.0.0.1", 8080, timeout=0.8)
        try:
            conn.request("GET", "/api/health")
            resp = conn.getresponse()
            if resp.status == 200:
                data = json.loads(resp.read(4096))
                if (isinstance(data, dict) and data.get("service") == "Local AI Server Core"
                        and data.get("status") == "ok" and data.get("port") == 8080):
                    return child is None or child.poll() is None
        except (OSError, ValueError, http.client.HTTPException):
            pass
        finally:
            conn.close()
        time.sleep(0.25)
    return False


def start_server_core(timeout_sec):
    # One helper owns startup, registration, and timeout cleanup.
    child = None
    ready = False
    try:
        child = _spawn_server_core()
        if not register_child_pid(child.pid):
            return False
        ready = wait_server_core(timeout_sec, child)
        return ready
    except OSError as error:
        print(f"[Web] {error}", file=sys.stderr)
        return False
    finally:
        if child is not None and not ready and child.poll() is None:
            child.terminate()
            child.wait(timeout=3)


def main():
    if len(sys.argv) > 1:
        cmd = sys.argv[1]
        if cmd == "--menu":
            m_name = sys.argv[2] if len(sys.argv) > 2 else None
            m_size = sys.argv[3] if len(sys.argv) > 3 else None
            print_menu_banner(m_name, m_size)
        elif cmd == "--optimize" and len(sys.argv) > 2:
            game = choose_game_exception() if "--ask-game-exception" in sys.argv[3:] else None
            run_optimization(sys.argv[2], game_pid=game)
        elif cmd == "--start-core":
            timeout = float(sys.argv[2]) if len(sys.argv) > 2 else 8.0
            sys.exit(0 if start_server_core(timeout) else 1)
        elif cmd == "--spawn-core":
            pid = _spawn_server_core().pid
            if pid > 0:
                print(pid)
            else:
                sys.exit(1)
        elif cmd == "--wait-core":
            t_sec = 8.0
            if len(sys.argv) > 2:
                try:
                    t_sec = float(sys.argv[2])
                except Exception:
                    t_sec = 8.0
            sys.exit(0 if wait_server_core(t_sec) else 1)
        elif cmd == "--register-child" and len(sys.argv) > 2:
            try:
                register_child_pid(int(sys.argv[2]))
            except Exception:
                pass
        elif cmd == "--restore":
            if not restore():
                sys.exit(1)
        elif cmd == "--guardian" and len(sys.argv) > 3:
            try:
                run_guardian(int(sys.argv[2]), sys.argv[3])
            except Exception:
                pass
        else:
            print_menu_banner()
    else:
        print_menu_banner()


if __name__ == "__main__":
    main()
