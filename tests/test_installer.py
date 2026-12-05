"""§5.1.7 installer with a temporary HOME; R6 installer/runtime config consistency.

macOS only (plutil). Always runs with --no-load: launchd is never touched."""
import json
import os
import shutil
import subprocess
import sys
import unittest

from helpers import BASE_ENV, PY, REPO, TempDirCase

INSTALL = os.path.join(REPO, "mac", "install.sh")
LABEL = "local.sab-test.installer"


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("plutil"), "macOS only")
class InstallerTest(TempDirCase):
    def setUp(self):
        super().setUp()
        self.home = self.path("home")
        os.makedirs(self.home)
        bindir = self.path("bin")
        os.makedirs(bindir)
        os.symlink(PY, os.path.join(bindir, "python3"))      # the test interpreter
        self.env = dict(BASE_ENV, HOME=self.home, PATH=bindir + os.pathsep + BASE_ENV["PATH"])
        self.launcher = os.path.join(self.home, ".local", "bin", "SAB-Test.sh")
        self.plist = os.path.join(self.home, "Library", "LaunchAgents", LABEL + ".plist")

    def install(self, *args, env=None):
        return subprocess.run(["bash", INSTALL, "--no-load", "--skip-venv-check", "--label", LABEL,
                               "--name", "SAB Test", "--log-dir", self.path("lalogs")] + list(args),
                              env=env or self.env, capture_output=True, text=True, timeout=60)

    def user_config(self, **kw):
        d = os.path.join(self.home, ".config", "ssh-audio-bridge")
        os.makedirs(d, exist_ok=True)
        data = {"remote_host": "receiver.test"}
        data.update(kw)
        p = os.path.join(d, "config.json")
        with open(p, "w") as f:
            json.dump(data, f)
        return p

    def test_install_lint_paths_and_remove(self):
        cfgp = self.user_config()
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        lint = subprocess.run(["plutil", "-lint", self.plist], capture_output=True, text=True)
        self.assertEqual(lint.returncode, 0, lint.stdout)
        plist = json.loads(subprocess.run(["plutil", "-convert", "json", "-o", "-", self.plist],
                                          capture_output=True, text=True).stdout)
        self.assertEqual(plist["Label"], LABEL)
        self.assertEqual(plist["ProgramArguments"], [self.launcher])
        self.assertEqual(plist["KeepAlive"], {"SuccessfulExit": False})
        self.assertTrue(plist["StandardOutPath"].startswith(self.tmp))
        with open(self.launcher) as f:
            text = f.read()
        self.assertIn("C='%s'" % cfgp, text)
        self.assertIn("--instance '%s'" % LABEL, text)
        # only temp paths and the repo itself: no other user's or machine's paths
        for line in text.splitlines():
            for word in line.replace("'", " ").replace('"', " ").split():
                if word.startswith("/"):
                    self.assertTrue(word.startswith(self.tmp) or word.startswith(REPO)
                                    or word == "/bin/sh", word)
        r = subprocess.run(["bash", INSTALL, "--no-load", "--remove", "--label", LABEL,
                            "--name", "SAB Test"], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(self.plist) or os.path.exists(self.launcher))

    def test_invalid_config_blocks_install(self):
        self.user_config(remote_host="-oProxyCommand=x")
        r = self.install()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("config check failed", r.stderr)
        self.assertFalse(os.path.exists(self.plist) or os.path.exists(self.launcher))

    def test_missing_config_blocks_install(self):
        r = self.install()
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(os.path.exists(self.plist))

    def test_r6_env_var_is_not_what_gets_validated(self):
        good = self.write_config("elsewhere.json")
        self.user_config(remote_host="-bad")             # what launchd would really read
        env = dict(self.env, SSH_AUDIO_BRIDGE_CONFIG=good)
        r = self.install(env=env)
        self.assertNotEqual(r.returncode, 0, "validated the env file instead of the default")
        self.assertIn("SSH_AUDIO_BRIDGE_CONFIG", r.stderr)
        self.assertFalse(os.path.exists(self.launcher))

    def test_r6_explicit_config_is_baked_in_and_used_at_runtime(self):
        good = self.write_config("explicit.json")
        self.user_config(remote_host="default.invalid")
        r = self.install("--config", good)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("config: %s" % good, r.stdout)
        # Run the generated launcher the way launchd would: empty environment, no
        # SSH_AUDIO_BRIDGE_CONFIG. The launcher waits for <repo>/.venv/bin/python; give
        # it one by pointing a copy of the launcher at a scratch repo with a venv link.
        with open(self.launcher) as f:
            text = f.read()
        scratch = self.path("repo")
        shutil.copytree(os.path.join(REPO, "bridge"), os.path.join(scratch, "bridge"))
        shutil.copytree(os.path.join(REPO, "mac"), os.path.join(scratch, "mac"))
        os.makedirs(os.path.join(scratch, ".venv", "bin"))
        os.symlink(PY, os.path.join(scratch, ".venv", "bin", "python"))
        text = text.replace("P='%s'" % REPO, "P='%s'" % scratch)
        run = self.path("launcher-copy.sh")
        with open(run, "w") as f:
            f.write(text)
        os.chmod(run, 0o755)
        env = {"HOME": self.home, "PATH": "/usr/bin:/bin",
               "SSH_AUDIO_BRIDGE_CONFIG": self.path("decoy-does-not-exist.json")}
        out = subprocess.run(["env", "-i"] + ["%s=%s" % kv for kv in env.items()] +
                             ["sh", "-c", '"$0" --check-config', run],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        info = json.loads(out.stdout)
        self.assertEqual(info["config_file"], good)
        self.assertEqual(info["instance"], LABEL)


if __name__ == "__main__":
    unittest.main()
