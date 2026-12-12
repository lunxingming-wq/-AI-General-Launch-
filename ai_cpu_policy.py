#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ai_cpu_policy.py - Dynamic CPU topology & hybrid P-core / E-core affinity policy (Windows x64/arm64).

Automatically inspects the host CPU via Win32 GetLogicalProcessorInformationEx:
  * Hybrid CPUs (e.g. Intel 12th/13th/14th Gen & Core Ultra P-cores + E-cores):
      - Pins llama-server inference threads to 1 logical thread per physical P-core.
      - Temporarily guides the active interactive foreground app onto E-cores while
        the engine runs so desktop apps/browsers stay responsive without stealing P-cores.
      - Persists every modified thread's original affinity in a per-session SQLite
        journal so affinities are cleanly restored even after a crash or forced close.
  * Non-hybrid CPUs (e.g. AMD Ryzen, older Intel, uniform-core CPUs):
      - Computes optimal physical-core thread count cleanly without forcing invalid
        affinity masks, and launches the engine directly without touching foreground apps.
"""

import ctypes as ct
from ctypes import wintypes as wt
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import uuid

kernel = ct.WinDLL("kernel32", use_last_error=True)
user = ct.WinDLL("user32", use_last_error=True)
adv = ct.WinDLL("advapi32", use_last_error=True)
SIZE = ct.c_size_t
HANDLE = wt.HANDLE


def api(dll, name, result, *arguments):
    fn = getattr(dll, name)
    fn.argtypes = arguments
    fn.restype = result
    return fn


open_process = api(kernel, "OpenProcess", HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
close = api(kernel, "CloseHandle", wt.BOOL, HANDLE)
get_mask = api(kernel, "GetProcessAffinityMask", wt.BOOL, HANDLE, ct.POINTER(SIZE), ct.POINTER(SIZE))
set_mask = api(kernel, "SetProcessAffinityMask", wt.BOOL, HANDLE, SIZE)
wait = api(kernel, "WaitForSingleObject", wt.DWORD, HANDLE, wt.DWORD)
release = api(kernel, "ReleaseMutex", wt.BOOL, HANDLE)
create_mutex = api(kernel, "CreateMutexW", HANDLE, ct.c_void_p, wt.BOOL, wt.LPCWSTR)
image_name = api(kernel, "QueryFullProcessImageNameW", wt.BOOL, HANDLE, wt.DWORD, wt.LPWSTR, ct.POINTER(wt.DWORD))
get_lpi_ex = api(kernel, "GetLogicalProcessorInformationEx", wt.BOOL, wt.DWORD, ct.c_void_p, ct.POINTER(wt.DWORD))
foreground = api(user, "GetForegroundWindow", wt.HWND)
window_pid = api(user, "GetWindowThreadProcessId", wt.DWORD, wt.HWND, ct.POINTER(wt.DWORD))
class_name = api(user, "GetClassNameW", ct.c_int, wt.HWND, wt.LPWSTR, ct.c_int)
open_token = api(adv, "OpenProcessToken", wt.BOOL, HANDLE, wt.DWORD, ct.POINTER(HANDLE))
token_info = api(adv, "GetTokenInformation", wt.BOOL, HANDLE, ct.c_int, ct.c_void_p, wt.DWORD, ct.POINTER(wt.DWORD))
sid_size = api(adv, "GetLengthSid", wt.DWORD, ct.c_void_p)
CURRENT = HANDLE(-1)
WAIT_TIMEOUT = 258


class _GroupAffinity(ct.Structure):
    _fields_ = [("Mask", SIZE), ("Group", wt.WORD), ("Reserved", wt.WORD * 3)]


class _ProcessorRelationship(ct.Structure):
    _fields_ = [
        ("Flags", wt.BYTE),
        ("EfficiencyClass", wt.BYTE),
        ("Reserved", wt.BYTE * 20),
        ("GroupCount", wt.WORD),
        ("GroupMask", _GroupAffinity * 1),
    ]


def detect_cpu_topology():
    """
    Detect physical CPU cores and hybrid P-core/E-core masks dynamically.
    Returns dict:
      is_hybrid: bool
      p_threads: int (recommended inference thread count)
      p_mask: int (1 thread per physical P-core, or 0 if unavailable)
      e_mask: int (all E-core logical CPUs on hybrid CPUs, else 0)
      e_count: int
      total_physical: int
      desc: str
      llama_cpu_flags: str
    """
    logical_total = os.cpu_count() or 4
    cores = []
    try:
        length = wt.DWORD(0)
        get_lpi_ex(0, None, ct.byref(length))
        if length.value > 0:
            buf = ct.create_string_buffer(length.value)
            if get_lpi_ex(0, buf, ct.byref(length)):
                offset = 0
                while offset + 8 <= length.value:
                    rel = ct.c_uint32.from_buffer(buf, offset).value
                    size = ct.c_uint32.from_buffer(buf, offset + 4).value
                    if size <= 0:
                        break
                    if rel == 0 and offset + 8 + ct.sizeof(_ProcessorRelationship) <= length.value:
                        pr = _ProcessorRelationship.from_buffer(buf, offset + 8)
                        gm = pr.GroupMask[0]
                        if gm.Group == 0 and gm.Mask:
                            cores.append((int(pr.EfficiencyClass), int(gm.Mask)))
                    offset += size
    except Exception:
        cores = []

    if not cores:
        phys = max(2, logical_total // 2)
        return {
            "is_hybrid": False,
            "p_threads": phys,
            "p_mask": 0,
            "e_mask": 0,
            "e_count": 0,
            "total_physical": phys,
            "desc": f"{phys} CPU threads (auto)",
            "llama_cpu_flags": f"-t {phys} -tb {phys}",
        }

    classes = sorted({c[0] for c in cores})
    if len(classes) >= 2:
        max_ec = classes[-1]
        p_cores = [m for ec, m in cores if ec == max_ec]
        e_cores = [m for ec, m in cores if ec < max_ec]
        p_mask = 0
        for m in p_cores:
            p_mask |= (m & -m)  # 1 logical thread per physical P-core
        e_mask = 0
        for m in e_cores:
            e_mask |= m
        p_threads = len(p_cores)
        e_count = len(e_cores)
        p_hex = f"0x{p_mask:04X}"
        e_hex = f"0x{e_mask:04X}"
        return {
            "is_hybrid": True,
            "p_threads": p_threads,
            "p_mask": p_mask,
            "e_mask": e_mask,
            "e_count": e_count,
            "total_physical": len(cores),
            "desc": f"Hybrid CPU: {p_threads} P-cores (1 thr/core, {p_hex}) + {e_count} E-cores ({e_hex}) for foreground apps",
            "llama_cpu_flags": f"-t {p_threads} -tb {p_threads} -C {p_hex} -Cb {p_hex} --cpu-strict 1 --cpu-strict-batch 1",
        }

    # Uniform (non-hybrid) CPU: e.g., AMD Ryzen or older Intel
    p_mask = 0
    for _, m in cores:
        p_mask |= (m & -m)
    phys = len(cores)
    p_hex = f"0x{p_mask:04X}" if p_mask else "0"
    return {
        "is_hybrid": False,
        "p_threads": phys,
        "p_mask": p_mask,
        "e_mask": 0,
        "e_count": 0,
        "total_physical": phys,
        "desc": f"Uniform CPU: {phys} physical cores (1 thr/core)",
        "llama_cpu_flags": f"-t {phys} -tb {phys}" + (f" -C {p_hex} -Cb {p_hex}" if p_mask else ""),
    }


_TOPO = detect_cpu_topology()
IS_HYBRID = _TOPO["is_hybrid"]
P_CORES = _TOPO["p_mask"]
E_CORES = _TOPO["e_mask"]


def owner(proc):
    token = HANDLE()
    if not open_token(proc, 8, ct.byref(token)):
        return None
    try:
        size = wt.DWORD()
        token_info(token, 1, None, 0, ct.byref(size))
        buf = ct.create_string_buffer(size.value)
        if not token_info(token, 1, buf, len(buf), ct.byref(size)):
            return None
        sid = ct.c_void_p.from_buffer(buf).value
        return ct.string_at(sid, sid_size(sid))
    finally:
        close(token)


def mask(proc):
    value, system = SIZE(), SIZE()
    if get_mask(proc, ct.byref(value), ct.byref(system)):
        return value.value
    return None


def path_of(proc):
    buf = ct.create_unicode_buffer(32768)
    size = wt.DWORD(len(buf))
    return Path(buf.value) if image_name(proc, 0, buf, ct.byref(size)) else None


def foreground_pid():
    hwnd = foreground()
    if not hwnd:
        return 0
    name = ct.create_unicode_buffer(256)
    class_name(hwnd, name, len(name))
    if name.value in {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}:
        return 0
    pid = wt.DWORD()
    window_pid(hwnd, ct.byref(pid))
    return pid.value


class Entry(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("usage", wt.DWORD), ("pid", wt.DWORD),
                ("heap", SIZE), ("module", wt.DWORD), ("threads", wt.DWORD),
                ("parent", wt.DWORD), ("priority", wt.LONG), ("flags", wt.DWORD),
                ("exe", wt.WCHAR * 260)]


snapshot = api(kernel, "CreateToolhelp32Snapshot", HANDLE, wt.DWORD, wt.DWORD)
first = api(kernel, "Process32FirstW", wt.BOOL, HANDLE, ct.POINTER(Entry))
next_entry = api(kernel, "Process32NextW", wt.BOOL, HANDLE, ct.POINTER(Entry))


class GroupAffinity(ct.Structure):
    _fields_ = [("mask", SIZE), ("group", wt.WORD), ("reserved", wt.WORD * 3)]


class ThreadEntry(ct.Structure):
    _fields_ = [(name, wt.DWORD) for name in
                ("size", "usage", "tid", "pid", "priority", "delta", "flags")]


open_thread = api(kernel, "OpenThread", HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
thread_pid = api(kernel, "GetProcessIdOfThread", wt.DWORD, HANDLE)
thread_times = api(kernel, "GetThreadTimes", wt.BOOL, HANDLE, *([ct.POINTER(wt.FILETIME)] * 4))
thread_affinity = api(kernel, "GetThreadGroupAffinity", wt.BOOL, HANDLE, ct.POINTER(GroupAffinity))
set_thread = api(kernel, "SetThreadAffinityMask", SIZE, HANDLE, SIZE)
thread_first = api(kernel, "Thread32First", wt.BOOL, HANDLE, ct.POINTER(ThreadEntry))
thread_next = api(kernel, "Thread32Next", wt.BOOL, HANDLE, ct.POINTER(ThreadEntry))


def current_mask(handle):
    value = GroupAffinity()
    if thread_affinity(handle, ct.byref(value)) and value.group == 0:
        return value.mask


def created(handle, times):
    fields = [wt.FILETIME() for _ in range(4)]
    if times(handle, *(ct.byref(f) for f in fields)):
        return fields[0].dwHighDateTime << 32 | fields[0].dwLowDateTime


proc_times = api(kernel, "GetProcessTimes", wt.BOOL, HANDLE, *([ct.POINTER(wt.FILETIME)] * 4))


def entries(snap, kind, begin, advance):
    item = kind()
    item.size = ct.sizeof(item)
    ok = begin(snap, ct.byref(item))
    while ok:
        yield item
        item.size = ct.sizeof(item)
        ok = advance(snap, ct.byref(item))


class ForegroundPolicy:
    def __init__(self, engine_pid, journal):
        self.excluded = {0, engine_pid, os.getpid()}
        self.user_sid = owner(CURRENT)
        self.system_dir = Path(os.environ["SystemRoot"])
        self.db = sqlite3.connect(journal)
        self.db.execute("CREATE TABLE IF NOT EXISTS held "
                        "(tid INTEGER PRIMARY KEY, birth INTEGER, original INTEGER, applied INTEGER)")
        self.held = {tid: (birth, original, applied) for tid, birth, original, applied
                     in self.db.execute("SELECT tid,birth,original,applied FROM held")}
        self.restore(set())

    def restore(self, keep):
        removed = []
        for tid in self.held.keys() - keep:
            birth, original, applied = self.held[tid]
            handle = open_thread(0x60, False, tid)
            if not handle:
                if ct.get_last_error() == 87:  # thread exited
                    removed.append(tid)
                continue
            try:
                stamp = created(handle, thread_times)
                if stamp is None:
                    continue
                if stamp == birth:
                    current = current_mask(handle)
                    if current is None or (current == applied and not set_thread(handle, original)):
                        continue
                removed.append(tid)
            finally:
                close(handle)
        if removed:
            with self.db:
                self.db.executemany("DELETE FROM held WHERE tid=?", ((i,) for i in removed))
            for tid in removed:
                del self.held[tid]

    def targets(self, pid, snap):
        if not E_CORES:
            return {}
        tree = {}
        for e in entries(snap, Entry, first, next_entry):
            tree.setdefault(e.parent, []).append(e.pid)
        pending = [(pid, 0)]
        result = {}
        while pending:
            candidate, parent_birth = pending.pop()
            if candidate in self.excluded or candidate in result:
                continue
            h = open_process(0x1000, False, candidate)
            if not h:
                continue
            try:
                path = path_of(h)
                birth = created(h, proc_times)
                if not path or not birth or birth < parent_birth or owner(h) != self.user_sid:
                    continue
                explorer = path == self.system_dir / "explorer.exe"
                if path.name.lower() in ("llama-server.exe", "llama-server-idle.exe") or (path.is_relative_to(self.system_dir) and not explorer):
                    continue
                result[candidate] = (mask(h) or 0) & E_CORES
                # Explorer launches independent applications, not renderer helpers.
                if not explorer:
                    pending.extend((child, birth) for child in tree.get(candidate, ()))
            finally:
                close(h)
        return result

    def tick(self, pid):
        if not E_CORES or pid in self.excluded or self.user_sid is None:
            self.restore(set())
            return
        snap = snapshot(6, 0)
        if snap == ct.c_void_p(-1).value:
            return
        changes = []
        keep = set()
        try:
            targets = self.targets(pid, snap)
            for entry in entries(snap, ThreadEntry, thread_first, thread_next):
                applied = targets.get(entry.pid)
                if not applied:
                    continue
                tid = entry.tid
                handle = open_thread(0x60, False, tid)
                if not handle:
                    continue
                try:
                    if thread_pid(handle) != entry.pid:
                        continue
                    birth = created(handle, thread_times)
                    before = current_mask(handle)
                    if not birth or not before:
                        continue
                    old = self.held.get(tid)
                    if old and old[0] == birth:
                        keep.add(tid)
                        continue
                    if before != applied:
                        changes.append((tid, birth, before, applied, handle))
                        handle = None
                finally:
                    if handle:
                        close(handle)
            self.restore(keep)
            if changes:
                # Commit the undo information before the first OS mutation.
                with self.db:
                    self.db.executemany("INSERT OR REPLACE INTO held VALUES (?,?,?,?)",
                                        (item[:4] for item in changes))
                for tid, birth, before, applied, handle in changes:
                    self.held[tid] = (birth, before, applied)
                    if current_mask(handle) == before:
                        set_thread(handle, applied)
        finally:
            for *_, handle in changes:
                close(handle)
            close(snap)


def journal_path():
    session = wt.DWORD()
    session_id = api(kernel, "ProcessIdToSessionId", wt.BOOL, wt.DWORD, ct.POINTER(wt.DWORD))
    if not session_id(os.getpid(), ct.byref(session)):
        raise ct.WinError(ct.get_last_error())
    return Path(tempfile.gettempdir()) / ("qidong_affinity_%d.sqlite" % session.value)


def recover():
    mutex = create_mutex(None, False, r"Local\qidong_foreground_ecores")
    if not mutex:
        raise ct.WinError(ct.get_last_error())
    try:
        if wait(mutex, 1000) in (0, 0x80):
            try:
                policy = ForegroundPolicy(0, journal_path())
                policy.db.close()
            finally:
                release(mutex)
    finally:
        close(mutex)


def watch(engine_pid, ready_name):
    engine = open_process(0x00100000 | 0x1000, False, engine_pid)
    if not engine:
        return
    mutex = create_mutex(None, False, r"Local\qidong_foreground_ecores")
    acquired = False
    policy = None
    try:
        if not mutex:
            raise ct.WinError(ct.get_last_error())
        event = api(kernel, "OpenEventW", HANDLE, wt.DWORD, wt.BOOL, wt.LPCWSTR)(2, False, ready_name)
        if not event:
            raise ct.WinError(ct.get_last_error())
        try:
            api(kernel, "SetEvent", wt.BOOL, HANDLE)(event)
        finally:
            close(event)
        while wait(engine, 0) == WAIT_TIMEOUT:
            if not acquired:
                acquired = wait(mutex, 100) in (0, 0x80)
            if acquired:
                if policy is None:
                    policy = ForegroundPolicy(engine_pid, journal_path())
                policy.tick(foreground_pid())
            if wait(engine, 300) != WAIT_TIMEOUT:
                break
    finally:
        if policy is not None:
            policy.restore(set())
            policy.db.close()
        if acquired:
            release(mutex)
        if mutex:
            close(mutex)
        close(engine)


sys.path.insert(0, str(Path(__file__).resolve().parent))
from adaptive_policy import lower_memory_plan, spawn_engine


def run(command):
    report = {}
    code = _run_once(command, report)
    if "reader" in report:
        report["reader"].join()
    if code and report.get("oom") and not report.get("ready") and not report.get("incompatible"):
        retry = lower_memory_plan(report["command"])
        if retry != report["command"]:
            print("[Engine] Startup allocation failed. Retrying once with a smaller memory budget.", flush=True)
            return _run_once(retry, {"retry": True})
    return code


def _run_once(command, report):
    if not command:
        return 1
    # On non-hybrid CPUs (no distinct E-cores), launch directly without foreground affinity pinning.
    if not (IS_HYBRID and P_CORES and E_CORES):
        proc = spawn_engine(command, report)
        try:
            return proc.wait()
        except KeyboardInterrupt:
            if proc.poll() is None:
                proc.terminate()
                proc.wait()
            return 0

    orig_mask = mask(CURRENT)
    if not set_mask(CURRENT, P_CORES):
        # Fallback cleanly if OS restricts affinity mutation
        return spawn_engine(command, report).wait()

    name = "Local\\qidong_ready_" + uuid.uuid4().hex
    ready = api(kernel, "CreateEventW", HANDLE, ct.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR)(None, True, False, name)
    if not ready:
        if orig_mask:
            set_mask(CURRENT, orig_mask)
        raise ct.WinError(ct.get_last_error())
    proc = None
    try:
        proc = spawn_engine(command, report)
        set_mask(CURRENT, E_CORES)
        while proc.poll() is None:
            api(kernel, "ResetEvent", wt.BOOL, HANDLE)(ready)
            watcher = subprocess.Popen(
                [sys.executable, "-B", __file__, "--watch", str(proc.pid), name],
                creationflags=0x00000008 | subprocess.CREATE_NEW_PROCESS_GROUP,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            if wait(ready, 5000) != 0 and proc.poll() is None:
                raise RuntimeError("Foreground affinity watcher failed to start.")
            while watcher.poll() is None and proc.poll() is None:
                wait(proc._handle, 300)
        return proc.wait()
    finally:
        close(ready)
        if orig_mask:
            set_mask(CURRENT, orig_mask)
        if proc is not None and proc.poll() is None:
            proc.terminate()
            proc.wait()
        if proc is not None:
            recover()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--detect-bat"]:
        t = _TOPO
        p_hex = f"0x{t['p_mask']:04X}" if t["p_mask"] else "0"
        e_hex = f"{t['e_mask']:X}" if t["e_mask"] else "0"
        output = f"{1 if t['is_hybrid'] else 0}|{t['p_threads']}|{p_hex}|{e_hex}|{t['desc']}|{t['llama_cpu_flags']}"
        if "--include-affinity" in sys.argv[2:]:
            output += f"|{mask(CURRENT) or 0}"
        print(output)
    elif sys.argv[1:2] == ["--watch"]:
        watch(int(sys.argv[2]), sys.argv[3])
    elif sys.argv[1:2] == ["--recover"]:
        recover()
    else:
        raise SystemExit(run(sys.argv[1:]))
