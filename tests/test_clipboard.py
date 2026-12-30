import subprocess
import unittest
from unittest import mock

from tests.helpers import TempRepoTestCase
from wordle_golf import clipboard


class ClipboardTests(TempRepoTestCase):
    def test_read_text_returns_what_pbpaste_prints(self):
        completed = subprocess.CompletedProcess([], 0, "Bo\nWordle 2,020 4/6\n", "")
        with (
            mock.patch.object(clipboard.shutil, "which", return_value="/usr/bin/pbpaste"),
            mock.patch.object(clipboard.subprocess, "run", return_value=completed) as run,
            mock.patch.dict("os.environ", {"LC_ALL": "C"}),
        ):
            self.assertEqual(clipboard.read_text(), "Bo\nWordle 2,020 4/6\n")
        self.assertEqual(run.call_args.args[0], ["/usr/bin/pbpaste"])
        # Without a UTF-8 locale pbpaste replaces the emoji and separators.
        self.assertEqual(run.call_args.kwargs["env"]["LC_CTYPE"], "UTF-8")
        self.assertNotIn("LC_ALL", run.call_args.kwargs["env"])

    def test_without_the_macos_tools_the_error_says_so(self):
        with mock.patch.object(clipboard.shutil, "which", return_value=None):
            with self.assertRaisesRegex(clipboard.ClipboardError, "needs macOS"):
                clipboard.read_text()
            image = self.paths.root / "a.png"
            image.write_bytes(b"png")
            with self.assertRaisesRegex(clipboard.ClipboardError, "needs macOS"):
                clipboard.copy_png(image)

    def test_copy_png_passes_the_path_as_an_argument(self):
        image = self.paths.root / 'odd "name".png'
        image.write_bytes(b"png")
        with (
            mock.patch.object(clipboard.shutil, "which", return_value="/usr/bin/osascript"),
            mock.patch.object(clipboard.subprocess, "run") as run,
        ):
            clipboard.copy_png(image)
        command = run.call_args.args[0]
        self.assertEqual(command[:2], ["/usr/bin/osascript", "-e"])
        self.assertNotIn("odd", command[2])
        self.assertEqual(command[3:], [str(image.resolve())])

    def test_copy_failures_carry_the_reason(self):
        with self.assertRaisesRegex(clipboard.ClipboardError, "missing file"):
            clipboard.copy_png(self.paths.root / "absent.png")
        image = self.paths.root / "a.png"
        image.write_bytes(b"png")
        error = subprocess.CalledProcessError(1, ["osascript"], stderr="not allowed (-1743)\n")
        with (
            mock.patch.object(clipboard.shutil, "which", return_value="/usr/bin/osascript"),
            mock.patch.object(clipboard.subprocess, "run", side_effect=error),
            self.assertRaisesRegex(clipboard.ClipboardError, r"not allowed \(-1743\)"),
        ):
            clipboard.copy_png(image)
        with (
            mock.patch.object(clipboard.shutil, "which", return_value="/usr/bin/osascript"),
            mock.patch.object(clipboard.subprocess, "run", side_effect=OSError("cannot execute")),
            self.assertRaisesRegex(clipboard.ClipboardError, "cannot execute"),
        ):
            clipboard.copy_png(image)


if __name__ == "__main__":
    unittest.main()
