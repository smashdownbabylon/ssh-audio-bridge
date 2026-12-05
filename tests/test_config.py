"""§5.1.2 config validation and command building; R7 invalid remote_host; C1 classifier."""
import json
import os
import shlex
import unittest
from unittest import mock

from helpers import C, TempDirCase


def cfg(**kw):
    d = {"remote_host": "receiver.test"}
    d.update(kw)
    return C.validate(d)


class LoadTest(TempDirCase):
    def test_missing_file(self):
        with mock.patch.dict(os.environ, {"HOME": self.tmp}), \
                mock.patch.object(C, "REPO", self.tmp):
            os.environ.pop(C.ENV_VAR, None)
            with self.assertRaisesRegex(C.ConfigError, "no config file"):
                C.load()

    def test_explicit_missing_is_error_not_fallthrough(self):
        good = self.write_config()
        with mock.patch.dict(os.environ, {C.ENV_VAR: good}):
            with self.assertRaisesRegex(C.ConfigError, "does not exist"):
                C.load(self.path("nope.json"))

    def test_env_missing_is_error(self):
        with mock.patch.dict(os.environ, {C.ENV_VAR: self.path("nope.json")}):
            with self.assertRaisesRegex(C.ConfigError, "does not exist"):
                C.load()

    def test_env_ignored_when_asked(self):
        good = self.write_config()
        with mock.patch.dict(os.environ, {C.ENV_VAR: good, "HOME": self.tmp}), \
                mock.patch.object(C, "REPO", self.tmp):
            self.assertEqual(C.load()["_path"], good)
            with self.assertRaises(C.ConfigError):
                C.load(use_env=False)

    def test_invalid_json(self):
        p = self.path("bad.json")
        with open(p, "w") as f:
            f.write("{nope")
        with self.assertRaisesRegex(C.ConfigError, "invalid JSON"):
            C.load(p)

    def test_example_config_is_valid(self):
        c = C.load(os.path.join(C.REPO, "mac", "config.example.json"))
        self.assertEqual(c["remote_host"], "receiver.local")


class ValidateTest(unittest.TestCase):
    def bad(self, regex, **kw):
        with self.assertRaisesRegex(C.ConfigError, regex):
            C.validate(kw)

    def test_errors(self):
        self.bad("remote_host is required")
        self.bad("remote_host is required", remote_host="")
        self.bad("unknown key", remote_host="h", pi_host="x")
        self.bad("ssh_port", remote_host="h", ssh_port="22")
        self.bad("ssh_port", remote_host="h", ssh_port=True)
        self.bad("ssh_port", remote_host="h", ssh_port=70000)
        self.bad("sr must", remote_host="h", sr=48000.0)
        self.bad("auto_start", remote_host="h", auto_start="yes")
        self.bad("remote_user", remote_host="h", remote_user="a b")
        self.bad("remote_dir", remote_host="h", remote_dir="~/a b")
        self.bad("remote_dir", remote_host="h", remote_dir="$(x)")
        self.bad("sink_target", remote_host="h", sink_target="a b")
        self.bad("source", remote_host="h", source="mic")
        with self.assertRaisesRegex(C.ConfigError, "JSON object"):
            C.validate([])

    def test_forbidden_ssh_options(self):
        for o in ("StrictHostKeyChecking=no", "stricthostkeychecking=accept-new",
                  "UserKnownHostsFile=/dev/null", "ProxyCommand=nc %h %p",
                  "KnownHostsCommand=/bin/true", "LocalCommand=x", "CheckHostIP=no"):
            self.bad("may not set", remote_host="h", ssh_options=[o])
        self.bad("Key=value", remote_host="h", ssh_options=["-oFoo=bar"])
        self.bad("Key=value", remote_host="h", ssh_options=["Compression"])
        cfg(ssh_options=["Compression=no"])

    def test_r7_invalid_remote_host(self):
        for h in ("-oProxyCommand=x", "-p", "-", "", " ", "a b", "h;rm -rf x", "h$(x)",
                  "h`x`", "user@host"):
            with self.assertRaises(C.ConfigError, msg=h):
                C.validate({"remote_host": h})
        for u in ("-l", "-oX=y"):
            with self.assertRaises(C.ConfigError, msg=u):
                C.validate({"remote_host": "h", "remote_user": u})
        for h in ("receiver.local", "192.0.2.7", "fe80::1%en0", "rx-1"):
            cfg(remote_host=h)


class CommandTest(unittest.TestCase):
    def test_ssh_argv_strict_always(self):
        for c in (cfg(), cfg(ssh_options=["Compression=no"], ssh_port=2222,
                             ssh_key="~/k", known_hosts_file="~/kh", remote_user="pi")):
            for keepalive in (False, True):
                a = C.ssh_argv(c, keepalive=keepalive)
                self.assertIn("StrictHostKeyChecking=yes", a)
                self.assertIn("BatchMode=yes", a)
                self.assertFalse(any(x.lower().endswith("stricthostkeychecking=no") for x in a))
                # R7: the destination always follows "--" directly, at the very end
                self.assertEqual(a[-2], "--")
                self.assertEqual(a[-1], C.destination(c))

    def test_ssh_argv_options(self):
        a = C.ssh_argv(cfg(ssh_port=2222, ssh_key="/k", known_hosts_file="/kh", remote_user="pi"))
        self.assertEqual(a[a.index("-p") + 1], "2222")
        self.assertEqual(a[a.index("-i") + 1], "/k")
        self.assertIn("UserKnownHostsFile=/kh", a)
        self.assertEqual(a[-1], "pi@receiver.test")

    def test_remote_command_quoting(self):
        c = cfg(sink_target="node.name-1", flag_file="sab/flag", stats_file="/tmp/s.log",
                sink_command="aplay -f S16_LE -D 'hw:1,0'", remote_dir="~/x/y/")
        rc = C.remote_command(c)
        words = shlex.split(rc)
        self.assertEqual(words[0], "env")
        self.assertEqual(words[-1], "~/x/y/bridge/remote.sh")
        env = dict(w.split("=", 1) for w in words[1:-1])
        self.assertEqual(env["SAB_SINK_CMD"], "aplay -f S16_LE -D 'hw:1,0'")
        self.assertEqual(env["SAB_FLAG_FILE"], "sab/flag")
        self.assertEqual(env["SAB_RATE"], "48000")
        self.assertNotIn("SAB_PRINT_CONFIG", env)
        rc2 = C.remote_command(c, extra_env=[("SAB_PRINT_CONFIG", "1")])
        self.assertTrue(rc2.startswith("env SAB_PRINT_CONFIG=1 "))

    def test_switch_argv(self):
        self.assertIsNone(C.switch_argv(cfg(), "status"))
        a = C.switch_argv(cfg(switch_command="~/bin/sw"), "on")
        self.assertEqual(a[-1], "~/bin/sw on")
        with self.assertRaises(ValueError):
            C.switch_argv(cfg(switch_command="x"), "rm")


class ClassifyTest(unittest.TestCase):
    """C1: only ssh's own failures (exit 255 + ssh's message) are fatal."""

    def test_hostkey(self):
        for text in ("Host key verification failed.",
                     "No ED25519 host key is known for h and you have requested strict "
                     "checking.\nHost key verification failed.",
                     "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
                     "@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n"):
            self.assertEqual(C.classify_ssh_failure(255, text), "hostkey", text)

    def test_auth(self):
        for text in ("pi@h: Permission denied (publickey).",
                     "h: Permission denied (publickey,password).",
                     "Warning: x\npi@h: Permission denied (publickey)."):
            self.assertEqual(C.classify_ssh_failure(255, text), "auth", text)

    def test_r2_remote_errors_are_not_fatal(self):
        remote = "mkdir: cannot create directory '/root/x': Permission denied"
        for rc in (1, 126, 127, 0, -15, None):
            self.assertIsNone(C.classify_ssh_failure(rc, remote))
            self.assertIsNone(C.classify_ssh_failure(rc, "Host key verification failed."))
        # even with 255 (e.g. remote 'exit 255'), a plain remote message is not ssh's
        self.assertIsNone(C.classify_ssh_failure(255, remote))
        self.assertIsNone(C.classify_ssh_failure(255, "sh: x: Permission denied"))
        burst = "\n".join("cp: /x/%d: Permission denied" % i for i in range(200))
        self.assertIsNone(C.classify_ssh_failure(1, burst))
        self.assertIsNone(C.classify_ssh_failure(255, burst))

    def test_transient(self):
        self.assertIsNone(C.classify_ssh_failure(
            255, "ssh: connect to host h port 22: Connection refused"))
        self.assertIsNone(C.classify_ssh_failure(255, "Connection timed out during banner"))


if __name__ == "__main__":
    unittest.main()
