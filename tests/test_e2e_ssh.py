"""End-to-end over real SSH against an sshd container (§5.1.5, §5.1.6, R1-R3, R8).

The receiver runs in tests/docker (sshd, python3, fake real-time pw-cat). Keys are
generated per run; the host key is enrolled with tools/trust-host.sh (pinned
known_hosts file) and the receiver files are installed with tools/sync-remote.sh.
Skipped when Docker is not available (or SAB_SKIP_DOCKER=1)."""
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest

from helpers import (BASE_ENV, PY, REPO, C, docker_ok, free_port, numpy_ok, rms,
                     tone_frequency, wait_for)

IMAGE = "sab-test-sshd:0.1"


def sh(*args, **kw):
    kw.setdefault("capture_output", True)
    kw.setdefault("text", True)
    return subprocess.run(list(args), **kw)


def fingerprint(pubfile):
    return sh("ssh-keygen", "-lf", pubfile).stdout.split()[1]


@unittest.skipUnless(docker_ok(), "needs Docker")
@unittest.skipUnless(numpy_ok(), "the tone source needs numpy")
class E2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="sab-e2e-")
        cls.keys = os.path.join(cls.tmp, "keys")
        os.makedirs(cls.keys)
        for name in ("client", "wrongclient", "hostA", "hostB"):
            sh("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "sab-test-" + name,
               "-f", os.path.join(cls.keys, name), check=True)
        r = sh("docker", "build", "-q", "-t", IMAGE, "-f", "docker/Dockerfile", ".",
               cwd=os.path.join(REPO, "tests"))
        if r.returncode:
            raise RuntimeError("docker build failed: " + r.stderr)
        cls.port = free_port()
        cls.container = None
        cls.start_receiver("hostA")
        cls.known_hosts = os.path.join(cls.tmp, "known_hosts")
        cls.env = dict(BASE_ENV, HOME=cls.tmp)

    @classmethod
    def tearDownClass(cls):
        if cls.container:
            sh("docker", "rm", "-f", cls.container)
        shutil.rmtree(cls.tmp, True)

    @classmethod
    def start_receiver(cls, hostkey):
        if cls.container:
            sh("docker", "rm", "-f", cls.container)
        name = "sab-e2e-%d-%s" % (os.getpid(), hostkey)
        r = sh("docker", "create", "--name", name, "-e", "HOSTKEY=" + hostkey,
               "-p", "127.0.0.1:%d:22" % cls.port, IMAGE)
        if r.returncode:
            raise RuntimeError(r.stderr)
        cls.container = name
        sh("docker", "cp", cls.keys + "/.", name + ":/keys/", check=True)
        sh("docker", "start", name, check=True)
        ok = wait_for(lambda: sh("ssh-keyscan", "-T", "2", "-p", str(cls.port), "-t", "ed25519",
                                 "127.0.0.1").stdout.strip() != "", 30, 0.5)
        if not ok:
            raise RuntimeError("sshd did not come up: " + sh("docker", "logs", name).stderr)

    # ---- helpers ----
    def config(self, name="config.json", **kw):
        d = {"remote_host": "127.0.0.1", "ssh_port": self.port, "remote_user": "pi",
             "ssh_key": os.path.join(self.keys, "client"), "known_hosts_file": self.known_hosts,
             "remote_dir": "~/sab", "source": "tone", "log_dir": os.path.join(self.tmp, "logs")}
        d.update(kw)
        p = os.path.join(self.tmp, name)
        with open(p, "w") as f:
            json.dump(d, f)
        return p

    def rx(self, cmd, user="pi"):
        return sh("docker", "exec", "-u", user, self.container, "sh", "-c", cmd)

    def trust(self, fp, known_hosts=None):
        return sh("bash", os.path.join(REPO, "tools", "trust-host.sh"), "127.0.0.1",
                  "--port", str(self.port), "--fingerprint", fp,
                  "--known-hosts", known_hosts or self.known_hosts)

    def ensure_trusted_and_synced(self):
        if not os.path.exists(self.known_hosts):
            r = self.trust(fingerprint(os.path.join(self.keys, "hostA.pub")))
            self.assertEqual(r.returncode, 0, r.stderr)
        cfg = self.config("sync.json")
        r = sh("bash", os.path.join(REPO, "tools", "sync-remote.sh"), "--config", cfg, "--apply",
               env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def sender(self, cfg_path, duration, extra=()):
        info = json.loads(sh(PY, os.path.join(REPO, "mac", "bridge_tray.py"), "--config", cfg_path,
                             "--check-config", env=self.env).stdout)
        t0 = time.monotonic()
        r = sh(*(info["sender"] + ["--duration", str(duration)] + list(extra)), env=self.env,
               timeout=60)
        return r, time.monotonic() - t0

    def pwcat_out(self):
        return subprocess.run(["docker", "exec", self.container, "cat", "/tmp/pwcat.out"],
                              capture_output=True).stdout

    def clear_rx(self):
        self.rx("rm -f /tmp/pwcat.out /tmp/pwcat.argv /run/user/1000/sab/flag", user="root")

    def print_config(self, cfg_path, extra_env=()):
        cfg = C.load(cfg_path)
        cmd = C.remote_command(cfg, extra_env=[("SAB_PRINT_CONFIG", "1")] + list(extra_env))
        r = sh(*(C.ssh_argv(cfg) + [cmd]), env=self.env, stdin=subprocess.DEVNULL, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return dict(line.split("=", 1) for line in r.stdout.splitlines())

    # ---- tests (run in name order; the host-key change test restarts the receiver) ----
    def test_1_trust_host(self):
        """§5.1.6 trust-host.sh."""
        kh = os.path.join(self.tmp, "kh-trust")
        fp_a = fingerprint(os.path.join(self.keys, "hostA.pub"))
        fp_b = fingerprint(os.path.join(self.keys, "hostB.pub"))
        r = self.trust(fp_b, kh)                                # mismatch -> refused
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertFalse(os.path.exists(kh) and os.path.getsize(kh))
        r = self.trust(fp_a, kh)                                # match -> added
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(kh) as f:
            before = f.read()
        self.assertIn("[127.0.0.1]:%d ssh-ed25519 " % self.port, before)
        r = self.trust(fp_a, kh)                                # again -> no duplicate
        self.assertEqual(r.returncode, 0)
        with open(kh) as f:
            self.assertEqual(f.read(), before)

    def test_2_tone_end_to_end(self):
        """§5.1.5: the received audio is a 440 Hz tone (sync-remote installs the receiver)."""
        self.ensure_trusted_and_synced()
        self.clear_rx()
        r, _ = self.sender(self.config(target_ms=100), 4)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        raw = self.pwcat_out()
        self.assertGreater(len(raw), 48000 * 4 * 2, "less than 2 s of audio received")
        self.assertGreater(rms(raw), 1000)
        self.assertAlmostEqual(tone_frequency(raw), 440, delta=5)
        argv = json.loads(self.rx("head -1 /tmp/pwcat.argv").stdout)
        self.assertNotIn("--target", argv)

    def test_3_flag_off_writes_nothing(self):
        self.ensure_trusted_and_synced()
        self.clear_rx()
        r, _ = self.sender(self.config(flag_file="sab/flag"), 3)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(self.pwcat_out(), b"")
        self.assertNotEqual(self.rx("test -e /tmp/pwcat.argv").returncode, 0)

    def test_4_r1_r3_runtime_dir_and_resolved_flag(self):
        """R1/R3: XDG_RUNTIME_DIR is unset in this SSH session; the flag resolves to
        /run/user/1000/... both then and when it is set to that directory."""
        self.ensure_trusted_and_synced()
        self.clear_rx()
        cfg = self.config(flag_file="sab/flag", sink_target="node.test")
        self.assertEqual(self.rx("echo ${XDG_RUNTIME_DIR:-unset}").stdout.strip(), "unset")
        c = self.print_config(cfg)
        self.assertEqual(c["flag"], "/run/user/1000/sab/flag")
        self.assertEqual(c["play"], "0")
        c2 = self.print_config(cfg, [("XDG_RUNTIME_DIR", "/run/user/1000")])
        self.assertEqual(c2["flag"], c["flag"])
        self.rx("mkdir -p /run/user/1000/sab && echo 1 > /run/user/1000/sab/flag")
        self.assertEqual(self.print_config(cfg)["play"], "1")
        r, _ = self.sender(cfg, 3)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertGreater(rms(self.pwcat_out()), 1000)
        argv = json.loads(self.rx("head -1 /tmp/pwcat.argv").stdout)
        self.assertEqual(argv[-2:], ["--target", "node.test"])

    def test_5_r2_remote_permission_denied_is_retried(self):
        """R2 over real ssh: remote stderr 'Permission denied' + exit 1/126 -> retry."""
        self.ensure_trusted_and_synced()
        for body in ("echo \"mkdir: cannot create directory '/root/x': Permission denied\" >&2; exit 1",
                     "echo 'sh: 1: ./x: Permission denied' >&2; exit 126",
                     "i=0; while [ $i -lt 200 ]; do echo \"cat: /x/$i: Permission denied\" >&2;"
                     " i=$((i+1)); done; exit 1"):
            self.rx("mkdir -p ~/fake/bridge && printf '%s\\n' '#!/bin/sh' "
                    + json.dumps(body) + " > ~/fake/bridge/remote.sh && chmod 755 ~/fake/bridge/remote.sh")
            r, _ = self.sender(self.config(remote_dir="~/fake"), 4)
            self.assertEqual(r.returncode, 0, body + "\n" + r.stdout)
            self.assertGreaterEqual(r.stdout.count("started"), 2, r.stdout)
            self.assertNotIn("AUTHENTICATION FAILED", r.stdout)

    def test_6_wrong_client_key_exits_4(self):
        self.ensure_trusted_and_synced()
        r, dt = self.sender(self.config(ssh_key=os.path.join(self.keys, "wrongclient")), 10)
        self.assertEqual(r.returncode, 4, r.stdout)
        self.assertEqual(r.stdout.count("started"), 1)
        self.assertLess(dt, 8)

    def test_9_r8_changed_host_key(self):
        """R8: the receiver comes back with a different host key."""
        self.ensure_trusted_and_synced()
        type(self).start_receiver("hostB")
        self.clear_rx()
        cfg = self.config()
        r, dt = self.sender(cfg, 10)
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertEqual(r.stdout.count("started"), 1, "retried")
        self.assertIn("HOST KEY VERIFICATION FAILED", r.stdout)
        self.assertLess(dt, 8)
        self.assertEqual(self.pwcat_out(), b"")
        # headless app: stops, does not restart, logs the reason
        t0 = time.monotonic()
        h = sh(PY, os.path.join(REPO, "mac", "bridge_tray.py"), "--config", cfg, "--no-gui",
               env=self.env, timeout=60)
        self.assertEqual(h.returncode, 3, h.stdout + h.stderr)
        self.assertIn("host key verification failed", h.stdout.lower())
        self.assertLess(time.monotonic() - t0, 20)
        # --status reports it (switch configured so the status goes over ssh)
        st = json.loads(sh(PY, os.path.join(REPO, "mac", "bridge_tray.py"), "--config",
                           self.config("st.json", switch_command="true"), "--status",
                           env=self.env).stdout)
        self.assertEqual(st["remote"], {"error": "host key verification failed"})
        # trust-host refuses B (A is enrolled), file unchanged
        with open(self.known_hosts) as f:
            before = f.read()
        r = self.trust(fingerprint(os.path.join(self.keys, "hostB.pub")))
        self.assertEqual(r.returncode, 3, r.stderr)
        with open(self.known_hosts) as f:
            self.assertEqual(f.read(), before)


if __name__ == "__main__":
    unittest.main()
