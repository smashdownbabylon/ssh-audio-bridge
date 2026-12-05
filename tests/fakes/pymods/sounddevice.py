"""Test double for the sounddevice module (only what bridge/sender.py's device
source uses). Each InputStream calls back with a constant non-zero int16 signal
from a thread. FAKE_SD_STALL_FIRST=N makes the first stream stop calling back
after N blocks, as CoreAudio does when another app changes the device's sample
rate mid-capture; later streams run normally."""
import os
import threading
import time

import numpy as np

_opened = [0]


def _initialize():
    pass


def _terminate():
    pass


def query_devices(name, kind=None):
    return {"name": name, "default_samplerate": 44100.0}


class InputStream:
    def __init__(self, samplerate, channels, dtype, device, blocksize, callback):
        _opened[0] += 1
        self.n = _opened[0]
        self.sr, self.ch, self.bs, self.cb = samplerate, channels, blocksize, callback
        self.stop_ev = threading.Event()
        limit = int(os.environ.get("FAKE_SD_STALL_FIRST", "0"))
        self.limit = limit if (self.n == 1 and limit) else None

    def _run(self):
        sent = 0
        block = np.full((self.bs, self.ch), 1000 * self.n, dtype="int16")
        while not self.stop_ev.is_set():
            if self.limit is not None and sent >= self.limit:
                time.sleep(0.01)              # stalled: no more callbacks
                continue
            self.cb(block, self.bs, None, None)
            sent += 1
            time.sleep(self.bs / self.sr)

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def abort(self):
        self.stop_ev.set()

    def close(self):
        self.stop_ev.set()
