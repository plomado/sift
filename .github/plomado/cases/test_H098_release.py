"""Keep preview notes, manifest and publish requests on the same version."""
import runpy
import unittest
from pathlib import Path

release_tag = runpy.run_path(str(Path(__file__).resolve().parents[3] / "tools/package.py"))[
    "release_tag"
]


class ReleaseTests(unittest.TestCase):
    def test_preview_and_publish(self):
        for requested in ("", "v0.1.0"):
            self.assertEqual(release_tag("0.1.0", "# Sift v0.1.0", requested), "v0.1.0")

    def test_stale_notes_and_wrong_tags(self):
        with self.assertRaises(ValueError):
            release_tag("0.1.1", "# Sift v0.1.0", "")
        for requested in ("0.1.0", "v0.1.1", "V0.1.0", " ", "v0.1.0\n"):
            with self.subTest(requested=requested), self.assertRaises(ValueError):
                release_tag("0.1.0", "# Sift v0.1.0", requested)


if __name__ == "__main__":
    unittest.main()
