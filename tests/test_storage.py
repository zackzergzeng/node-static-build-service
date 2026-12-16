"""Exercise disk budgets and log retention with disposable local directories."""
import contextlib
import fcntl
import io
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
INSTALLED = not (ROOT / "check-and-build.sh").exists()
SCRIPTS = Path("/usr/local/bin") if INSTALLED else ROOT / ".github/scripts"
BUILD = (SCRIPTS if INSTALLED else ROOT) / "check-and-build.sh"
sys.path.insert(0, str(SCRIPTS))
import node_storage as storage


def free(mib):
    return SimpleNamespace(f_bavail=mib * 256, f_frsize=4096, f_bfree=99999999)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.logs, self.work, self.output = (self.data / key for key in ("logs", "work", "output"))
        self.logs.mkdir()
        self.log = self.logs / storage.CHECK
        dist = self.data / "dist"
        (dist / "v22.1.0").mkdir(parents=True)
        (dist / "v22.1.0/SHASUMS256.txt").write_text("a" * 64 + "  node-v22.1.0.tar.gz\n")
        self.env = dict(PATH=os.environ["PATH"], DATA_DIR=str(self.data), NODE_VERSION="v22.1.0",
                        SKIP_GPG_VERIFY="1", NODE_DIST_URL=dist.as_uri(), CHECK_LOG_MAX_MIB="1")
        self.enterContext(patch.dict(os.environ, self.env, clear=True))

    def build(self, *args, fail=False, **env):
        result = subprocess.run(["bash", BUILD, *args], env={**self.env, **env}, timeout=10,
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(result.returncode != 0, fail, result.stdout)
        return result.stdout

    def old(self, name):
        path = self.logs / name
        path.write_text("previous build")
        os.utime(path, (1, 1))
        return path

    def test_combined_space_includes_unique_donors_and_excludes_the_base(self):
        self.work.mkdir()
        self.output.mkdir()
        plan = dict(dependencies={k: dict(from_node=v) for k, v in
                                  zip("abc", ("v22.1.0", "v24.2.0", "v24.2.0"))})
        with patch("os.statvfs", return_value=free(6399)) as stats:
            with self.assertRaisesRegex(ValueError, "work, .*output: need 6400 MiB, available 6399 MiB"):
                storage.space(self.work, self.output, "build", "v22.1.0", plan)
            stats.assert_called_once_with(self.work)
        with patch("os.statvfs", return_value=free(2304)):
            storage.space(self.work, self.output, "sources", "v22.1.0", plan)

    def test_separate_mounts_must_each_fit(self):
        with patch.object(Path, "stat", side_effect=[SimpleNamespace(st_dev=n) for n in (1, 2)]), \
                patch("os.statvfs", side_effect=[free(9999), free(511)]):
            with self.assertRaisesRegex(ValueError, "output: need 512 MiB, available 511 MiB"):
                storage.space(self.work, self.output, "build", "v22.1.0", {})

    def test_shortage_stops_before_fetch_but_simple_check_still_works(self):
        for key in ("MIN_WORK_MIB", "MIN_OUTPUT_MIB"):
            result = self.build(fail=True, **{key: "999999999"})
            self.assertIn("insufficient space for build", result)
            self.assertEqual([p.name for p in self.work.iterdir()], [".lock"])
            self.assertFalse(list(self.output.iterdir()))
        self.build("--check", MIN_WORK_MIB="999999999", MIN_OUTPUT_MIB="999999999")
        self.assertIn("MIN_WORK_MIB", self.build(fail=True, MIN_WORK_MIB="2G"))

    def test_preview_rotation_conservative_expiry_and_retention(self):
        self.log.write_bytes(b"x" * storage.MIB)
        candidates = [self.old(f"build-node-v24.1.0-linux-arm64{s}.log")
                      for s in ("", "-local", "-custom-0123456789abcdef")]
        backups = [self.old(f"check-and-build.log.2026010{i}T000000.000000Z") for i in range(1, 6)]
        untouched = [self.old(n) for n in ("other.log", "node.tar.xz.asc", "check-and-build.log.1",
                                           "build-node-v24.1.0-linux-x64-custom-other.log")]
        recent = self.logs / "build-node-v24.1.0-linux-x64.log"
        recent.touch()
        before = set(self.logs.iterdir())
        preview = self.build("--preview-logs", NODE_DEPS_FILE="/unused")
        self.assertIn("Would rotate", preview)
        self.assertEqual(preview.count("Would remove"), 4)
        self.assertEqual(set(self.logs.iterdir()), before)
        self.assertFalse(self.output.exists() or self.work.exists())
        self.build("--check")
        self.assertTrue(all(p.exists() for p in [*untouched, *backups[1:], recent]))
        self.assertFalse(any(p.exists() for p in [*candidates, backups[0]]))
        rotated, = set(self.logs.iterdir()) - before
        self.assertEqual(rotated.read_bytes(), b"x" * storage.MIB)
        self.assertIn("sha256", self.log.read_text())

    def test_locked_logs_links_and_opt_out(self):
        self.log.write_bytes(b"x" * storage.MIB)
        old = self.old("build-node-v24.0.0-linux-x64.log")
        hardlink = self.old("build-node-v22.0.0-linux-x64.log")
        os.link(hardlink, self.data / "user-file")
        symlink = self.logs / "build-node-v26.0.0-linux-x64.log"
        symlink.symlink_to(old)
        with old.open() as held, self.log.open() as active:
            for file in (held, active):
                fcntl.flock(file, fcntl.LOCK_EX)
            self.assertIn("Skipped locked", self.build("--check"))
        self.build("--check", CHECK_LOG_MAX_MIB="0", BUILD_LOG_RETENTION_DAYS="0")
        self.assertTrue(old.exists() and self.log.stat().st_size >= storage.MIB)
        self.build("--check")
        self.assertFalse(old.exists())
        self.assertTrue(symlink.is_symlink() and hardlink.exists())
        self.log.unlink()
        self.log.symlink_to(hardlink)
        self.assertIn("unsafe", self.build("--check", fail=True))
        self.assertEqual(hardlink.read_text(), "previous build")

    def test_second_job_defers_rotation_until_first_writer_exits(self):
        # Stall a real check inside its local curl call. No polling or network.
        curl = self.data / "curl"
        curl.write_text(f'#!/bin/sh\necho ready >&3\nread -r line\nexec "{shutil.which("curl")}" "$@"\n')
        curl.chmod(0o755)
        env = {**self.env, "PATH": f"{self.data}:{self.env['PATH']}"}
        with subprocess.Popen(["bash", "-c", 'exec bash "$1" --check 3>&1 >/dev/null 2>&1', "test", BUILD],
                              env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True) as first:
            try:
                self.assertTrue(select.select([first.stdout], [], [], 5)[0])
                self.assertEqual(first.stdout.readline().strip(), "ready")
                with self.log.open("ab") as stream:
                    stream.write(b"x" * storage.MIB)
                self.assertIn("Skipping log maintenance", self.build("--check"))
                self.assertFalse(list(self.logs.glob("check-and-build.log.*")))
            finally:
                first.communicate("\n", timeout=10)
            self.assertEqual(first.returncode, 0)
        self.build("--check")
        self.assertEqual(len(list(self.logs.glob("check-and-build.log.*"))), 1)

    def test_recovery_after_interrupted_pruning(self):
        self.log.write_bytes(b"x" * storage.MIB)
        old = self.old("check-and-build.log.20260101T000000.000000Z")
        with patch.dict(os.environ, CHECK_LOG_BACKUPS="1"), contextlib.redirect_stdout(io.StringIO()):
            with patch.object(Path, "unlink", side_effect=InterruptedError), self.assertRaises(InterruptedError):
                storage.maintain(self.logs, False)
            self.assertEqual(len(list(self.logs.iterdir())), 2)
            storage.maintain(self.logs, False)
        self.assertFalse(old.exists())
        preserved, = self.logs.iterdir()
        self.assertEqual(preserved.stat().st_size, storage.MIB)

    @unittest.skipIf(os.geteuid() == 0, "requires a non-root user")
    def test_read_only_directory_allows_preview_and_preserves_original(self):
        self.log.write_bytes(b"x" * storage.MIB)
        self.logs.chmod(0o555)
        try:
            self.assertIn("Would rotate", self.build("--preview-logs"))
            self.assertIn("Permission denied", self.build("--check", fail=True))
            self.assertEqual(self.log.stat().st_size, storage.MIB)
        finally:
            self.logs.chmod(0o755)


if __name__ == "__main__":
    unittest.main()
