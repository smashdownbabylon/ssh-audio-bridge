"""§5.1.3 remote.sh with a fake pw-cat; R1 (unset XDG_RUNTIME_DIR, resolved paths)."""
import json
import math
import os
import shutil
import subprocess
import time
import unittest

from helpers import BASE_ENV, FAKES, REPO, TempDirCase, have, rms, tone_frequency
from bridge.wire import Config, pack

REMOTE_SH = os.path.join(REPO, "bridge", "remote.sh")


def tone_packets(seconds, cfg=Config()):
    n = int(seconds * 1000 / cfg.chunk_ms)
    out = []
    for seq in range(n):
        frames = []
        for i in range(cfg.frames):
            v = int(8000 * math.sin(2 * math.pi * 440 * (seq * cfg.frames + i) / cfg.sr))
            frames.append(v.to_bytes(2, "little", signed=True) * cfg.ch)
        out.append(pack(seq, 0, b"".join(frames), cfg.sr, cfg.ch))
    return out


class RemoteShTest(TempDirCase):
    def setUp(self):
        super().setUp()
        self.run_dir = self.path("run")
        os.makedirs(self.run_dir)
        self.out = self.path("pwcat.out")
        self.argv_file = self.path("pwcat.argv")
        self.env = dict(BASE_ENV, PATH=FAKES + os.pathsep + BASE_ENV["PATH"],
                        XDG_RUNTIME_DIR=self.run_dir, FAKE_PWCAT_OUT=self.out,
                        FAKE_PWCAT_ARGV=self.argv_file)

    def print_config(self, env):
        r = subprocess.run(["sh", REMOTE_SH], env=dict(env, SAB_PRINT_CONFIG="1"),
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "", "no stderr noise expected")
        return dict(line.split("=", 1) for line in r.stdout.splitlines())

    def stream(self, env, seconds=1.5):
        """Feed a real-time 440 Hz stream to remote.sh, return its exit status."""
        p = subprocess.Popen(["sh", REMOTE_SH], env=env, stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        t0 = time.monotonic()
        try:
            for i, pkt in enumerate(tone_packets(seconds)):
                due = t0 + i * 0.005
                if due > time.monotonic():
                    time.sleep(due - time.monotonic())
                p.stdin.write(pkt)
                p.stdin.flush()
        except BrokenPipeError:
            pass
        p.stdin.close()
        self.stderr = p.stderr.read().decode()
        p.stderr.close()
        p.wait(timeout=15)
        return p.returncode

    def pwcat_argv(self):
        if not os.path.exists(self.argv_file):
            return []
        with open(self.argv_file) as f:
            return [json.loads(line) for line in f]

    # ---- resolution (SAB_PRINT_CONFIG) ----
    def test_defaults(self):
        c = self.print_config(self.env)
        self.assertEqual(c["flag"], "(none: always play)")
        self.assertEqual(c["play"], "1")
        self.assertEqual(c["sink"], "pw-cat -p -a --rate 48000 --channels 2 --format s16 -")
        self.assertEqual(c["stats"], self.run_dir + "/ssh-audio-bridge/receiver-stats.log")

    def test_r1_unset_runtime_dir_falls_back_to_run_user(self):
        env = dict(self.env, SAB_FLAG_FILE="sab/flag", SAB_STATS_FILE="sab/stats.log")
        env.pop("XDG_RUNTIME_DIR")
        c = self.print_config(env)
        uid = os.getuid()
        self.assertEqual(c["runtime_dir"], "/run/user/%d" % uid)
        self.assertEqual(c["flag"], "/run/user/%d/sab/flag" % uid)
        self.assertEqual(c["stats"], "/run/user/%d/sab/stats.log" % uid)

    def test_absolute_paths_kept(self):
        c = self.print_config(dict(self.env, SAB_FLAG_FILE=self.path("f"),
                                   SAB_STATS_FILE="/tmp/x.log"))
        self.assertEqual(c["flag"], self.path("f"))
        self.assertEqual(c["stats"], "/tmp/x.log")

    def test_target_and_format_pass_through(self):
        c = self.print_config(dict(self.env, SAB_SINK_TARGET="node.x", SAB_RATE="44100",
                                   SAB_CHANNELS="1"))
        self.assertEqual(c["sink"], "pw-cat -p -a --rate 44100 --channels 1 --format s16 - "
                                    "--target node.x")
        c = self.print_config(dict(self.env, SAB_SINK_CMD="aplay -D hw:1"))
        self.assertEqual(c["sink"], "aplay -D hw:1")

    def test_flag_values(self):
        flag = os.path.join(self.run_dir, "sab", "flag")
        env = dict(self.env, SAB_FLAG_FILE="sab/flag")
        self.assertEqual(self.print_config(env)["play"], "0")          # absent
        os.makedirs(os.path.dirname(flag))
        for content, play in (("0\n", "0"), ("1\n", "1"), (" 1 \n", "1"), ("10", "0")):
            with open(flag, "w") as f:
                f.write(content)
            self.assertEqual(self.print_config(env)["play"], play, content)

    # ---- streaming through the fake pw-cat ----
    def test_stream_plays_tone_and_passes_target(self):
        rc = self.stream(dict(self.env, SAB_SINK_TARGET="node.test", SAB_TARGET_MS="50"))
        self.assertEqual(rc, 0, self.stderr)
        argv = self.pwcat_argv()
        self.assertEqual(len(argv), 1)
        self.assertEqual(argv[0][-2:], ["--target", "node.test"])
        self.assertEqual(argv[0][argv[0].index("--rate") + 1], "48000")
        with open(self.out, "rb") as f:
            raw = f.read()
        self.assertGreater(rms(raw), 1000)
        # Loose bound: on macOS, local pipes cause receiver underruns (see ARCHITECTURE),
        # which skew a short zero-crossing estimate. The strict 440 Hz check runs on
        # Linux in test_e2e_ssh.
        self.assertAlmostEqual(tone_frequency(raw), 440, delta=20)
        stats = os.path.join(self.run_dir, "ssh-audio-bridge", "receiver-stats.log")
        self.assertTrue(os.path.exists(stats))

    def test_flag_off_or_absent_writes_nothing(self):
        for setup in ("absent", "0"):
            env = dict(self.env, SAB_FLAG_FILE="sab/flag")
            if setup == "0":
                os.makedirs(os.path.join(self.run_dir, "sab"), exist_ok=True)
                with open(os.path.join(self.run_dir, "sab", "flag"), "w") as f:
                    f.write("0\n")
            self.assertEqual(self.stream(env, seconds=0.5), 0, self.stderr)
            self.assertEqual(self.pwcat_argv(), [], setup)
            self.assertFalse(os.path.exists(self.out), setup)

    def test_flag_on_plays(self):
        os.makedirs(os.path.join(self.run_dir, "sab"))
        with open(os.path.join(self.run_dir, "sab", "flag"), "w") as f:
            f.write("1\n")
        self.assertEqual(self.stream(dict(self.env, SAB_FLAG_FILE="sab/flag")), 0, self.stderr)
        self.assertEqual(len(self.pwcat_argv()), 1)

    def test_missing_pw_cat_exits_127(self):
        bindir = self.path("bin")
        os.makedirs(bindir)
        for tool in ("sh", "id", "tr", "dirname", "mkdir", "python3", "cat"):
            src = shutil.which(tool)
            if src:
                os.symlink(src, os.path.join(bindir, tool))
        env = dict(self.env, PATH=bindir)
        r = subprocess.run(["sh", REMOTE_SH], env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=10)
        self.assertEqual(r.returncode, 127)
        self.assertIn("pw-cat not found", r.stderr)
        self.assertEqual(self.print_config(env)["pw_cat"], "missing")


@unittest.skipUnless(have("sh"), "needs sh")
class SyntaxTest(unittest.TestCase):
    def test_sh_n(self):
        for f in ("bridge/remote.sh", "tools/status.sh", "tools/sync-remote.sh",
                  "tools/trust-host.sh", "tools/sim/run-sim.sh", "mac/install.sh", "tools/lib.sh"):
            shell = "sh" if f == "bridge/remote.sh" else "bash"
            r = subprocess.run([shell, "-n", os.path.join(REPO, f)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f + ": " + r.stderr)


if __name__ == "__main__":
    unittest.main()
