"""The switch contract, checked against examples/mixxx-exclusive-switch with a fake
process table (no Mixxx, no sound card needed)."""
import json
import os
import subprocess
import unittest

from helpers import BASE_ENV, PY, REPO, TempDirCase, C

SWITCH = os.path.join(REPO, "examples", "mixxx-exclusive-switch", "mixxx-exclusive-switch")


class SwitchExampleTest(TempDirCase):
    def setUp(self):
        super().setUp()
        self.proc = self.path("proc")
        self.run_dir = self.path("run")
        os.makedirs(self.proc)
        os.makedirs(self.run_dir)
        self.env = dict(BASE_ENV, XDG_RUNTIME_DIR=self.run_dir, SAB_SWITCH_PROC_ROOT=self.proc,
                        SAB_SWITCH_MIXXX_CMD="")

    def fake_proc(self, pid, *argv):
        d = os.path.join(self.proc, str(pid))
        os.makedirs(d)
        with open(os.path.join(d, "cmdline"), "wb") as f:
            f.write(b"\0".join(a.encode() for a in argv) + b"\0")

    def card(self, name, state):
        d = os.path.join(self.proc, "asound", name, "pcm0p", "sub0")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "status"), "w") as f:
            f.write(state)

    def status(self, **env):
        r = subprocess.run([PY, SWITCH, "status"], env=dict(self.env, **env),
                           capture_output=True, text=True, timeout=10)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.strip().splitlines()
        self.assertEqual(len(lines), 1, "status must print exactly one line")
        return json.loads(lines[0])

    def test_contract_keys_and_types(self):
        st = self.status()
        for k in ("enabled", "playing", "other_running"):
            self.assertIsInstance(st[k], bool, k)
        self.assertEqual((st["enabled"], st["playing"], st["other_running"]), (False, False, False))

    def test_values(self):
        self.fake_proc(10, "/usr/bin/mixxx", "--option")
        self.fake_proc(11, "python3", "receiver.py", "--transport", "stdin", "--sink", "pipe")
        self.fake_proc(12, "/usr/bin/pw-cat", "-p", "-", "--target", "node.card")
        self.card("MyCard", "state: RUNNING\nowner_pid   : 1\n")
        os.makedirs(os.path.join(self.run_dir, "sab"))
        with open(os.path.join(self.run_dir, "sab", "flag"), "w") as f:
            f.write("1\n")
        st = self.status(SAB_SWITCH_ALSA_CARD="MyCard", SAB_SWITCH_FLAG_FILE="sab/flag")
        self.assertEqual((st["enabled"], st["playing"], st["other_running"]), (True, True, True))
        self.assertEqual(st["mixxx"], [10])
        self.assertEqual(st["bridge"], [11, 12])
        self.card("MyCard", "closed\n")
        self.assertFalse(self.status(SAB_SWITCH_ALSA_CARD="MyCard")["playing"])
        # without a card: playing = a bridge sink process exists
        self.assertTrue(self.status()["playing"])
        self.assertFalse(self.status(SAB_SWITCH_SINK_MATCH="other.node")["playing"])
        self.assertFalse(self.status(SAB_SWITCH_MIXXX_BIN="/opt/mixxx")["other_running"])

    def test_on_off_flag_and_flag_path_matches_remote_sh(self):
        env = dict(self.env, SAB_SWITCH_FLAG_FILE="sab/flag")
        r = subprocess.run([PY, SWITCH, "off"], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(self.run_dir, "sab", "flag")) as f:
            self.assertEqual(f.read(), "0\n")
        # the same relative flag_file resolves to the same file in remote.sh
        out = subprocess.run(["sh", os.path.join(REPO, "bridge", "remote.sh")],
                             env=dict(env, SAB_FLAG_FILE="sab/flag", SAB_PRINT_CONFIG="1"),
                             capture_output=True, text=True).stdout
        self.assertIn("flag=%s/sab/flag" % self.run_dir, out)
        self.assertIn("play=0", out)

    def test_menu_app_accepts_the_example_output(self):
        import test_tray
        st = self.status()
        out, _, _ = test_tray.T.remote_view(C.validate({"remote_host": "h", "switch_command": "x"}),
                                            st, True, True, None)
        self.assertNotIn("state unknown", out)


if __name__ == "__main__":
    unittest.main()
