"""Sender exit codes through a fake ssh (C1/R2 without a network; the real-sshd
versions are in test_e2e_ssh.py), and the headless app stopping on a fatal error."""
import os
import subprocess
import time
import unittest

from helpers import BASE_ENV, FAKES, PY, REPO, TempDirCase, numpy_ok

SENDER = os.path.join(REPO, "bridge", "sender.py")


@unittest.skipUnless(numpy_ok(), "the tone source needs numpy")
class SenderFailureTest(TempDirCase):
    def setUp(self):
        super().setUp()
        self.env = dict(BASE_ENV, PATH=FAKES + os.pathsep + BASE_ENV["PATH"], HOME=self.tmp)

    def sender(self, mode, remote="true", duration=4):
        t0 = time.monotonic()
        r = subprocess.run([PY, SENDER, "--source", "tone", "--transport", "ssh", "--duration",
                            str(duration), "--ssh", "ssh -o BatchMode=yes -- pi@h",
                            "--remote", remote],
                           env=dict(self.env, FAKE_SSH_MODE=mode), capture_output=True,
                           text=True, timeout=30)
        return r, time.monotonic() - t0

    def test_hostkey_exits_3_without_retry(self):
        r, dt = self.sender("hostkey")
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertEqual(r.stdout.count("connection #"), 2)      # started + closed, once
        self.assertIn("HOST KEY VERIFICATION FAILED", r.stdout)
        self.assertLess(dt, 3)

    def test_auth_exits_4_without_retry(self):
        r, _ = self.sender("auth")
        self.assertEqual(r.returncode, 4, r.stdout)
        self.assertIn("AUTHENTICATION FAILED", r.stdout)

    def test_refused_is_retried(self):
        r, _ = self.sender("refused", duration=3)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertGreaterEqual(r.stdout.count("started"), 2)

    def test_r2_remote_permission_denied_is_retried(self):
        for remote in ("echo \"mkdir: cannot create directory '/x': Permission denied\" >&2; exit 1",
                       "echo 'sh: ./remote.sh: Permission denied' >&2; exit 126",
                       "i=0; while [ $i -lt 200 ]; do echo \"cp: /x/$i: Permission denied\" >&2;"
                       " i=$((i+1)); done; exit 1",
                       "echo 'pi@h: Permission denied (publickey).' >&2; exit 1"):
            r, _ = self.sender("local", remote=remote, duration=3)
            self.assertEqual(r.returncode, 0, remote + "\n" + r.stdout)
            self.assertGreaterEqual(r.stdout.count("started"), 2, remote)
            self.assertNotIn("AUTHENTICATION FAILED", r.stdout)


@unittest.skipUnless(numpy_ok(), "the fake sounddevice needs numpy")
class DeviceStallTest(TempDirCase):
    """A device that stops delivering (another app changed its sample rate) is
    reopened while the SSH stream stays up, instead of blocking forever."""

    def test_stalled_device_is_reopened_and_audio_resumes(self):
        out = self.path("pcm.bin")
        env = dict(BASE_ENV, PATH=FAKES + os.pathsep + BASE_ENV["PATH"], HOME=self.tmp,
                   PYTHONPATH=os.path.join(FAKES, "pymods"), FAKE_SD_STALL_FIRST="40",
                   SAB_DEVICE_STALL_S="0.5")
        r = subprocess.run([PY, SENDER, "--source", "device", "--device", "Fake 2ch",
                            "--transport", "ssh", "--duration", "3",
                            "--ssh", "ssh -o BatchMode=yes -- pi@h", "--remote", "cat > " + out],
                           env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("reopening", r.stdout)
        self.assertEqual(r.stdout.count("capturing 'Fake 2ch'"), 2, r.stdout)
        self.assertIn("device at 44100 Hz, sending 48000 Hz", r.stdout)
        self.assertEqual(r.stdout.count("connection #"), 2, "ssh should not reconnect")
        with open(out, "rb") as f:
            data = f.read()
        # the second stream's signal (2000 = 0x07d0, little-endian) reached the receiver
        self.assertIn(b"\xd0\x07\xd0\x07", data)


@unittest.skipUnless(numpy_ok(), "the tone source needs numpy")
class HeadlessFatalTest(TempDirCase):
    def test_headless_stops_and_does_not_restart(self):
        cfg = self.write_config(source="tone")
        env = dict(BASE_ENV, PATH=FAKES + os.pathsep + BASE_ENV["PATH"], HOME=self.tmp,
                   FAKE_SSH_MODE="hostkey", FAKE_SSH_LOG=self.path("ssh.log"))
        r = subprocess.run([PY, os.path.join(REPO, "mac", "bridge_tray.py"), "--config", cfg,
                            "--no-gui"], env=env, capture_output=True, text=True, timeout=40)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("host key verification failed", r.stdout.lower())
        with open(self.path("ssh.log")) as f:
            self.assertEqual(len(f.readlines()), 1, "ssh was retried")


if __name__ == "__main__":
    unittest.main()
