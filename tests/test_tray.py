"""Menu-bar app logic without a GUI: R4(a)(b) status keys, R5 install isolation,
--check-config, and the ssh failure paths of remote_status."""
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import unittest

from helpers import (BASE_ENV, FAKES, PY, REPO, Listener, TempDirCase, numpy_ok,
                     pid_alive, wait_for, C)


def load_tray(repo=REPO):
    spec = importlib.util.spec_from_file_location("bridge_tray_%d" % id(repo),
                                                  os.path.join(repo, "mac", "bridge_tray.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


T = load_tray()


def cfg(**kw):
    d = {"remote_host": "receiver.test", "switch_command": "sw", "output_label": "Out",
         "bridge_label": "BR", "other_label": "Mixxx"}
    d.update(kw)
    return C.validate(d)


class RemoteViewTest(unittest.TestCase):
    """R4(a)(b): what the menu shows for each switch status."""

    def test_old_keys_only_is_state_unknown_never_not_running(self):
        old = {"enabled": False, "mixxx": [], "bridge": [], "card_playback": ["closed"]}
        for running in (True, False):
            out, sw, icon = T.remote_view(cfg(), old, True, running, None)
            self.assertIn("state unknown", out)
            self.assertNotIn("not running", out)
            self.assertEqual(sw, "Switch Out (state unknown)")
            self.assertEqual(icon, "◐" if running else "○")
        out, _, _ = T.remote_view(cfg(), {"enabled": True, "mixxx": [1]}, True, True, None)
        self.assertIn("state unknown", out)

    def test_new_keys(self):
        c = cfg()
        on_play = {"enabled": True, "playing": True, "other_running": False}
        self.assertEqual(T.remote_view(c, on_play, True, True, None),
                         ("Out: ● BR playing", "Switch Out to Mixxx", "●"))
        self.assertEqual(T.remote_view(c, on_play, True, False, None)[2], "○")
        on_idle = dict(on_play, playing=False)
        self.assertEqual(T.remote_view(c, on_idle, True, True, None),
                         ("Out: BR (no stream yet)", "Switch Out to Mixxx", "◐"))
        off = {"enabled": False, "playing": False, "other_running": True}
        self.assertEqual(T.remote_view(c, off, True, True, None),
                         ("Out: Mixxx", "Switch Out to BR (stops Mixxx)", "◐"))
        off_dead = dict(off, other_running=False)
        self.assertEqual(T.remote_view(c, off_dead, True, False, None)[0], "Out: Mixxx (not running)")
        self.assertEqual(T.remote_view(c, on_play, True, True, "hostkey")[2], "⚠")

    def test_unreachable_error_and_no_switch(self):
        c = cfg()
        self.assertEqual(T.remote_view(c, None, False, False, None)[2], "…")
        self.assertEqual(T.remote_view(c, None, True, False, None)[2], "⚠")
        out, _, icon = T.remote_view(c, {"error": "host key verification failed"}, True, True, None)
        self.assertEqual(icon, "⚠")
        self.assertIn("host key", out)
        out, sw, icon = T.remote_view(cfg(switch_command=None), {}, True, True, None)
        self.assertEqual((out, sw, icon), ("Out: receiver reachable", None, "◐"))


class RemoteStatusTest(TempDirCase):
    """remote_status() through a fake ssh: old/new switch output, ssh failures."""

    def setUp(self):
        super().setUp()
        self.listener = Listener()
        self.addCleanup(self.listener.close)
        os.environ["PATH"] = FAKES + os.pathsep + BASE_ENV["PATH"]
        self.addCleanup(os.environ.__setitem__, "PATH", BASE_ENV["PATH"])

    def status(self, switch_output, mode="local"):
        sw = self.path("switch")
        with open(sw, "w") as f:
            f.write("#!/bin/sh\necho '%s'\n" % json.dumps(switch_output))
        os.chmod(sw, 0o755)
        os.environ["FAKE_SSH_MODE"] = mode
        self.addCleanup(os.environ.pop, "FAKE_SSH_MODE", None)
        c = cfg(remote_host="127.0.0.1", ssh_port=self.listener.port, switch_command=sw)
        return c, T.remote_status(c)

    def test_r4a_old_switch_output_shows_unknown(self):
        c, st = self.status({"enabled": True, "mixxx": [], "bridge": [1, 2],
                             "card_playback": ["state: RUNNING", "owner_pid   : 9"]})
        self.assertNotIn("error", st)
        self.assertIn("state unknown", T.remote_view(c, st, True, True, None)[0])

    def test_r4b_new_switch_output(self):
        c, st = self.status({"enabled": True, "playing": True, "other_running": False})
        self.assertEqual(T.remote_view(c, st, True, True, None)[0], "Out: ● BR playing")

    def test_ssh_failures(self):
        for mode, text in (("hostkey", "host key verification failed"),
                           ("auth", "SSH login failed")):
            _, st = self.status({}, mode=mode)
            self.assertEqual(st, {"error": text})
        _, st = self.status({}, mode="refused")
        self.assertIn("error", st)
        self.assertIn("Connection refused", st["error"])


def make_clone(dst):
    """A minimal copy of the repo that the app and sender can run from."""
    for d in ("bridge", "mac", "tools"):
        shutil.copytree(os.path.join(REPO, d), os.path.join(dst, d),
                        ignore=shutil.ignore_patterns("__pycache__", "config.json"))
    return dst


@unittest.skipUnless(numpy_ok(), "the tone source needs numpy")
class IsolationTest(TempDirCase):
    """R5: one install never signals another install's sender."""

    def setUp(self):
        super().setUp()
        # every sender connects to a fake ssh that just swallows the stream
        self.env = dict(BASE_ENV, PATH=FAKES + os.pathsep + BASE_ENV["PATH"], FAKE_SSH_MODE="local")
        self.config = self.write_config(source="tone", remote_dir="~/nonexistent-sab")
        # remote "command" for the fake ssh: run cat (via a remote_dir whose remote.sh is cat)
        rd = self.path("home", "rx", "bridge")
        os.makedirs(rd)
        with open(os.path.join(rd, "remote.sh"), "w") as f:
            f.write("#!/bin/sh\nexec cat >/dev/null\n")
        os.chmod(os.path.join(rd, "remote.sh"), 0o755)
        self.config = self.write_config(source="tone", remote_dir="~/rx")
        self.env["HOME"] = self.path("home")
        self.a = make_clone(self.path("cloneA"))
        self.b = make_clone(self.path("cloneB"))
        self.started = []
        self.addCleanup(self.kill_all)

    def kill_all(self):
        for pid in self.started:
            try:
                os.killpg(pid, signal.SIGKILL)
            except Exception:
                pass

    def app(self, clone, instance, *args):
        r = subprocess.run([PY, os.path.join(clone, "mac", "bridge_tray.py"), "--config",
                            self.config, "--instance", instance] + list(args),
                           env=self.env, capture_output=True, text=True, timeout=30)
        return r

    def start(self, clone, instance):
        r = self.app(clone, instance, "--start")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        pid = int(r.stdout.strip().splitlines()[-1].split("pid=")[1])
        self.started.append(pid)
        return pid

    def senders(self, clone, instance):
        r = self.app(clone, instance, "--status")
        return json.loads(r.stdout)["senders"]

    def test_r5_isolation(self):
        a1 = self.start(self.a, "one")
        a2 = self.start(self.a, "two")          # same clone, other label
        b1 = self.start(self.b, "one")          # other clone, same label
        self.assertEqual(len({a1, a2, b1}), 3)
        self.assertEqual(self.senders(self.a, "one"), [a1])
        self.assertEqual(self.senders(self.a, "two"), [a2])
        self.assertEqual(self.senders(self.b, "one"), [b1])
        # restarting A/one replaces only A/one's sender
        a1b = self.start(self.a, "one")
        self.assertTrue(wait_for(lambda: not pid_alive(a1), 5))
        self.assertTrue(pid_alive(a2) and pid_alive(b1))
        # --stop of A/two stops only A/two
        r = self.app(self.a, "two", "--stop")
        self.assertIn(str(a2), r.stdout)
        self.assertTrue(wait_for(lambda: not pid_alive(a2), 5))
        self.assertTrue(pid_alive(a1b) and pid_alive(b1))
        self.app(self.a, "one", "--stop")
        self.app(self.b, "one", "--stop")
        self.assertTrue(wait_for(lambda: not pid_alive(a1b) and not pid_alive(b1), 5))

    def test_r5_stale_pidfile_with_reused_pid_is_ignored(self):
        victim = subprocess.Popen(["sleep", "60"])
        self.addCleanup(victim.kill)
        tray = load_tray(self.a)
        tray.INSTANCE = "one"
        tray.P = tray.Paths(C.load(self.config), "one")
        os.makedirs(tray.P.dir, exist_ok=True)
        with open(tray.P.pidfile, "w") as f:
            json.dump({"pid": victim.pid, "instance": "one"}, f)
        self.assertEqual(self.senders(self.a, "one"), [])
        r = self.app(self.a, "one", "--stop")
        self.assertIn("not running", r.stdout)
        time.sleep(0.3)
        self.assertIsNone(victim.poll(), "an unrelated process was signalled")
        pid = self.start(self.a, "one")          # start also leaves it alone
        self.assertIsNone(victim.poll())
        self.assertEqual(self.senders(self.a, "one"), [pid])


class CheckConfigTest(TempDirCase):
    def test_check_config_and_errors(self):
        p = self.write_config(switch_command="sw", remote_user="pi")
        r = subprocess.run([PY, os.path.join(REPO, "mac", "bridge_tray.py"), "--config", p,
                            "--instance", "lbl", "--check-config"],
                           env=BASE_ENV, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["config_file"], p)
        self.assertEqual(out["sender"][-2:], ["--instance", "lbl"])
        self.assertEqual(out["switch_status"][-1], "sw status")
        self.assertIn("lbl", os.path.basename(out["pidfile"]))
        bad = self.write_config("bad.json", remote_host="-oProxyCommand=x")
        r = subprocess.run([PY, os.path.join(REPO, "mac", "bridge_tray.py"), "--config", bad,
                            "--check-config"], env=BASE_ENV, capture_output=True, text=True)
        self.assertEqual(r.returncode, 78)
        self.assertIn("may not start with '-'", r.stderr)


if __name__ == "__main__":
    unittest.main()
