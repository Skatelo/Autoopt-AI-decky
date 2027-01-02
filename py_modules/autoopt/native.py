"""The plugin's helper in Rust (its source is in ``rust/``). It looks through all processes while a game runs.

It is started once and then answers questions through a pipe. ``None`` instead of an answer means that it cannot run here,
for example on another type of processor. Then ``detector`` does the same work in Python.
"""
from __future__ import annotations

import os
import select
import shutil
import subprocess
import threading
from pathlib import Path

WAIT = 3.0  # seconds for an answer. Usually it takes a few thousandths of one
TRIES = 3


class Helper:
    def __init__(self, path: Path, *arguments: str):
        self._command, self._tries = [str(path), *arguments], TRIES
        self._process: subprocess.Popen | None = None
        self._lock = threading.Lock()  # questions come from several threads

    def ask(self, *question: str) -> str | None:
        with self._lock:
            if not self._tries or any("\n" in part for part in question):
                return None
            try:
                if not self._process:
                    if not os.access(self._command[0], os.X_OK):  # lost when Decky unpacks the plugin and may not set it again
                        os.chmod(self._command[0], 0o755)
                    self._process = subprocess.Popen(
                        self._command, bufsize=0, cwd="/", env={}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    )
                    self._free()
                self._process.stdin.write(" ".join(question).encode() + b"\n")
                if select.select([self._process.stdout], [], [], WAIT)[0]:
                    answer = self._process.stdout.readline()
                    if answer.endswith(b"\n"):
                        self._tries = TRIES
                        return answer[:-1].decode("utf-8", "replace")
            except OSError:
                pass
            self._stop()
            self._tries -= 1
            return None

    def _free(self) -> None:
        """Linux does not let an update write to a running program, and Decky hangs then. So a copy takes the place of its file."""
        path, copy = self._command[0], self._command[0] + ".new"
        try:
            shutil.copy2(path, copy)
            os.replace(copy, path)
        except OSError:
            Path(copy).unlink(missing_ok=True)

    def _stop(self) -> None:
        if process := self._process:
            self._process = None
            process.kill()
            process.wait()
            process.stdin.close()
            process.stdout.close()

    def close(self) -> None:
        with self._lock:
            self._stop()


helper = Helper(Path(__file__).resolve().parents[2] / "bin/autoopt-scan")
