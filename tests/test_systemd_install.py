import os
import shutil
import stat
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "deploy", "systemd", "install.sh")


@unittest.skipUnless(shutil.which("sh"), "needs a POSIX shell")
class InstallScriptTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = os.path.join(tmp.name, "home")
        bin_dir = os.path.join(tmp.name, "bin")
        os.makedirs(self.home)
        os.makedirs(bin_dir)
        self.calls = os.path.join(tmp.name, "calls")
        fake = os.path.join(bin_dir, "systemctl")
        with open(fake, "w") as f:
            f.write(f'#!/bin/sh\necho "$*" >> "{self.calls}"\n')
        os.chmod(fake, 0o755)
        self.env = {**os.environ, "HOME": self.home, "PATH": f"{bin_dir}:{os.environ['PATH']}"}

    def run_script(self):
        return subprocess.run(["sh", SCRIPT], env=self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=30)

    def test_installs_units_and_private_env_without_key(self):
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        env_file = os.path.join(self.home, ".config", "sportsodds", "odds.env")
        self.assertEqual(stat.S_IMODE(os.stat(env_file).st_mode), 0o600)
        with open(env_file) as f:
            lines = f.read().splitlines()
        self.assertIn("SPORTSODDS_SECRET_ODDS_API_KEY=", lines)
        self.assertIn(f"SPORTSODDS_REPO={ROOT}", lines)
        units = os.listdir(os.path.join(self.home, ".config", "systemd", "user"))
        self.assertEqual(sorted(units), ["sportsodds-nflverse-refresh.service",
                                         "sportsodds-nflverse-refresh.timer",
                                         "sportsodds-odds-window.service",
                                         "sportsodds-odds-window.timer"])
        with open(self.calls) as f:
            self.assertIn("--user enable --now sportsodds-nflverse-refresh.timer "
                          "sportsodds-odds-window.timer", f.read())
        self.assertIn("without a key", r.stdout)

    def test_rerun_keeps_existing_key(self):
        self.assertEqual(self.run_script().returncode, 0)
        env_file = os.path.join(self.home, ".config", "sportsodds", "odds.env")
        with open(env_file, "a") as f:
            f.write("SPORTSODDS_SECRET_ODDS_API_KEY=kept\n")
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("with a key", r.stdout)
        self.assertNotIn("kept", r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
