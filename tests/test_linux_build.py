"""Check the Linux build against the Windows build it is based on.

The Linux build is the Windows build with two differences and no others:
where the output goes, and the separator PyInstaller wants in --add-binary.
"""

import os
from pathlib import Path
import tempfile
import unittest

from compilation_scripts import build_manifest as manifest, build_support as support
from compilation_scripts.build_linux_wsl import publish_archive

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as handle:
        return handle.read()


class LinuxBuildTests(unittest.TestCase):
    def test_linux_arguments_differ_from_windows_only_where_they_must(self):
        windows = manifest.windows_arguments()
        linux = manifest.linux_arguments()
        self.assertEqual(len(windows), len(linux))
        differences = [(left, right) for left, right in zip(windows, linux) if left != right]
        expected = [(manifest.WINDOWS_DIST_DIR, manifest.LINUX_DIST_DIR)]
        expected += [(binary + ";.", binary + ":.") for binary in manifest.NATIVE_BINARIES]
        self.assertEqual(differences, expected)

    def test_linux_ships_the_same_inventory_as_windows(self):
        linux = [str(relative) for _, relative in support.distributed_files(ROOT, "linux")]
        windows = [str(relative) for _, relative in support.distributed_files(ROOT, "windows")]
        self.assertEqual(linux, windows)

    def test_the_linux_archive_is_not_a_zip(self):
        """ZIP has no permission bits every extractor restores, so the game would not start."""
        text = read("compilation_scripts", "linux_compilation.py")
        self.assertIn('"gztar"', text)
        self.assertNotIn("'zip'", text)
        self.assertNotIn('"zip"', text)

    def test_the_linux_audio_library_is_a_distributed_binary(self):
        """soloud.py selects this file on Linux, so the build has to carry the file."""
        self.assertIn("lin64-libsoloud.so", manifest.NATIVE_BINARIES)
        self.assertIn("lin64-libsoloud.so:.", manifest.linux_arguments())

    def test_wsl_removes_older_linux_archives_after_publishing(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "packages/linux"
            output.mkdir(parents=True)
            previous = output / f"{manifest.LINUX_ARCHIVE_PREFIX} old.tar.gz"
            previous.write_bytes(b"previous release")
            unrelated = output / "backup.tar.gz"
            unrelated.write_bytes(b"keep")
            source = root / f"{manifest.LINUX_ARCHIVE_PREFIX} new.tar.gz"

            with self.assertRaises(FileNotFoundError):
                publish_archive(source, output)
            self.assertEqual(set(output.iterdir()), {previous, unrelated})
            self.assertEqual(previous.read_bytes(), b"previous release")

            source.write_bytes(b"new release")
            publish_archive(source, output)
            published = output / source.name
            self.assertEqual(set(output.iterdir()), {published, unrelated})
            self.assertEqual(published.read_bytes(), b"new release")
            self.assertEqual(unrelated.read_bytes(), b"keep")


if __name__ == "__main__":
    unittest.main()
