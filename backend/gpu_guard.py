"""
Keeps the laptop cool and responsive while friends are using it.

Before the queue starts the next job it asks this guard. The guard says "wait"
when:

* the GPU is hotter than SOVEREIGN_GPU_PAUSE_C (default 83 C). It then waits
  until the GPU is back under SOVEREIGN_GPU_RESUME_C (default 72 C), so it
  does not flip on and off at one degree, or
* the last job finished less than SOVEREIGN_JOB_COOLDOWN_S seconds ago
  (default 0, so no gap). A gap of a second or two lets the fans catch up
  during a long run of requests.

A laptop GPU slows itself down near 87 C. Pausing a little earlier keeps
answers at full speed and the keyboard deck comfortable. Without an NVIDIA
GPU (or without pynvml) the temperature check is skipped.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Callable


def read_nvidia_temperature() -> float | None:
    try:
        import pynvml

        pynvml.nvmlInit()
        temps = [
            pynvml.nvmlDeviceGetTemperature(pynvml.nvmlDeviceGetHandleByIndex(index), pynvml.NVML_TEMPERATURE_GPU)
            for index in range(pynvml.nvmlDeviceGetCount())
        ]
        return float(max(temps)) if temps else None
    except Exception:
        return None


class GpuGuard:
    def __init__(
        self,
        pause_at: float | None = None,
        resume_at: float | None = None,
        cooldown_seconds: float | None = None,
        read_temperature: Callable[[], float | None] = read_nvidia_temperature,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.pause_at = float(pause_at if pause_at is not None else os.getenv("SOVEREIGN_GPU_PAUSE_C", "83"))
        self.resume_at = float(resume_at if resume_at is not None else os.getenv("SOVEREIGN_GPU_RESUME_C", "72"))
        self.cooldown_seconds = float(
            cooldown_seconds if cooldown_seconds is not None else os.getenv("SOVEREIGN_JOB_COOLDOWN_S", "0")
        )
        self.read_temperature = read_temperature
        self.clock = clock
        self._hot = False
        self._last_finished: float | None = None
        self._last_temperature: float | None = None
        self._lock = threading.Lock()

    def hold_reason(self) -> str | None:
        """None when a job may start now; otherwise a short reason to show people."""
        with self._lock:
            temperature = self.read_temperature()
            self._last_temperature = temperature
            if temperature is not None:
                if self._hot and temperature <= self.resume_at:
                    self._hot = False
                elif not self._hot and temperature >= self.pause_at:
                    self._hot = True
                if self._hot:
                    return f"GPU is cooling down ({temperature:.0f} °C)"
            if self._last_finished is not None and self.cooldown_seconds > 0:
                remaining = self.cooldown_seconds - (self.clock() - self._last_finished)
                if remaining > 0:
                    return "Short break between jobs"
            return None

    def job_finished(self) -> None:
        with self._lock:
            self._last_finished = self.clock()

    def status(self) -> dict:
        return {
            "temperature_c": self._last_temperature,
            "cooling": self._hot,
            "pause_at_c": self.pause_at,
            "resume_at_c": self.resume_at,
            "cooldown_seconds": self.cooldown_seconds,
        }
