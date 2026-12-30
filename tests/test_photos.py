import subprocess
import unittest
from unittest import mock

from tests.helpers import TempRepoTestCase
from wordle_golf import photos


class PhotosTests(TempRepoTestCase):
    def image(self, name):
        path = self.paths.root / name
        path.write_bytes(b"png")
        return path

    def test_missing_file_is_refused_before_anything_runs(self):
        with (
            mock.patch.object(photos.subprocess, "run") as run,
            self.assertRaisesRegex(photos.PhotosImportError, "missing file"),
        ):
            photos.import_to_photos([self.paths.root / "absent.png"])
        run.assert_not_called()

    def test_paths_are_passed_as_arguments_not_written_into_the_script(self):
        awkward = self.image('quote" and \\ slash.png')
        with (
            mock.patch.object(photos.shutil, "which", return_value="/usr/bin/osascript"),
            mock.patch.object(photos.subprocess, "run") as run,
        ):
            photos.import_to_photos([awkward, self.image("b.png")])
        command = run.call_args.args[0]
        self.assertEqual(command[:2], ["/usr/bin/osascript", "-e"])
        self.assertNotIn("quote", command[2])
        self.assertEqual(command[3:], [str(awkward.resolve()), str(self.image("b.png").resolve())])
        self.assertTrue(run.call_args.kwargs["check"])

    def test_failure_carries_the_reason(self):
        error = subprocess.CalledProcessError(1, ["osascript"], stderr="Not authorised (-1743)\n")
        with (
            mock.patch.object(photos.shutil, "which", return_value="/usr/bin/osascript"),
            mock.patch.object(photos.subprocess, "run", side_effect=error),
            self.assertRaisesRegex(photos.PhotosImportError, r"Not authorised \(-1743\)"),
        ):
            photos.import_to_photos([self.image("a.png")])

    def test_without_osascript_the_error_names_macos(self):
        with (
            mock.patch.object(photos.shutil, "which", return_value=None),
            self.assertRaisesRegex(photos.PhotosImportError, "needs macOS"),
        ):
            photos.import_to_photos([self.image("a.png")])


if __name__ == "__main__":
    unittest.main()
