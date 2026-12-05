"""Shared helpers for the ssh-audio-bridge tests (stdlib only)."""
import array
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAKES = os.path.join(REPO, "tests", "fakes")
PY = sys.executable
sys.path.insert(0, REPO)

from bridge import config as C  # noqa: E402

BASE_ENV = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
BASE_ENV.pop("SSH_AUDIO_BRIDGE_CONFIG", None)


def have(cmd):
    return shutil.which(cmd) is not None


def docker_ok():
    if os.environ.get("SAB_SKIP_DOCKER") == "1" or not have("docker"):
        return False
    return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


def numpy_ok():
    try:
        import numpy  # noqa: F401
        return True
    except ImportError:
        return False


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sab-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def path(self, *p):
        return os.path.join(self.tmp, *p)

    def write_config(self, name="config.json", **values):
        data = {"remote_host": "receiver.test", "log_dir": self.path("logs")}
        data.update(values)
        p = self.path(name)
        with open(p, "w") as f:
            json.dump(data, f)
        return p


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Listener:
    """A local TCP listener, so reachable() sees an 'ssh port' (no real sshd)."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]

    def close(self):
        self.sock.close()


def wait_for(pred, timeout=10.0, step=0.1):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(step)
    return pred()


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def tone_frequency(raw, sr=48000, ch=2, block=240):
    """Estimate the frequency of channel 0 of s16le audio by zero crossings.

    All-zero blocks (prefill/underrun silence the receiver inserts) are skipped, and
    crossings are only counted between samples of non-silent blocks."""
    a = array.array("h")
    a.frombytes(raw[: len(raw) - len(raw) % (2 * ch)])
    if sys.byteorder != "little":
        a.byteswap()
    x = a[::ch]
    keep = []
    for i in range(0, len(x) - block + 1, block):
        blk = x[i:i + block]
        keep.append(any(blk))
    crossings, samples = 0, 0
    prev = None
    for b, ok in enumerate(keep):
        if not ok:
            prev = None
            continue
        blk = x[b * block:(b + 1) * block]
        for v in blk:
            if prev is not None and (prev < 0) != (v < 0):
                crossings += 1
            prev = v
        samples += block
    return crossings / 2.0 / (samples / float(sr)) if samples else 0.0


def rms(raw):
    a = array.array("h")
    a.frombytes(raw[: len(raw) - len(raw) % 2])
    return (sum(v * v for v in a) / max(1, len(a))) ** 0.5
