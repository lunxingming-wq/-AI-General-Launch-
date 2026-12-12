"""Coordinate this ComfyUI worker with qidong on the same Windows account."""
import ctypes
import errno
import logging
import os
from pathlib import Path
import time


class DrawingLease:
    def __init__(self, enabled):
        self.enabled = enabled and os.name == "nt"
        self.file = None
        self.intent = None
        self.finished = 0.0

    def acquire(self):
        if not self.enabled or self.file is not None:
            return
        default = Path(os.environ["LOCALAPPDATA"]) / "qidong" / "gpu-handoff" / "gpu.lock"
        path = Path(os.environ.get("QIDONG_GPU_LEASE", default))
        path.parent.mkdir(parents=True, exist_ok=True)
        self.intent = self._lock(path.with_suffix(".drawing"))
        try:
            self.file = self._lock(path)
        except BaseException:
            self.intent.close()
            self.intent = None
            raise
        logging.info("[qidong] GPU acquired for drawing.")

    @staticmethod
    def _lock(path):
        import msvcrt
        f = path.open("a+b")
        reported = False
        try:
            while True:
                f.seek(0)
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    return f
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EDEADLK):
                        raise
                    if not reported:
                        logging.info("[qidong] Waiting for the active model to release the GPU.")
                        reported = True
                    time.sleep(0.2)
        except BaseException:
            f.close()
            raise

    def idle_delay(self):
        return max(0.0, self.finished + 8.0 - time.monotonic()) if self.file else None

    def release(self):
        if self.file is None:
            return
        # All model and executor caches have already been freed by the worker.
        kernel = ctypes.windll.kernel32
        kernel.SetProcessWorkingSetSize(ctypes.c_void_p(-1), ctypes.c_size_t(-1), ctypes.c_size_t(-1))
        self.file.close()
        self.intent.close()
        self.file = self.intent = None
        logging.info("[qidong] Drawing idle. Released GPU and trimmed the worker's resident memory.")
