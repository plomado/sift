"""H072. Prove the evidence check rejects a repeated risk and a missing docs check."""
import runpy
from pathlib import Path
import unittest

review = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'check.py'))['review']
EXAMPLE = """Pain: H001 recover the unsaved draft
Risk: H043 never overwrite a concurrent edit
Before: The draft disappeared on restart.
After: Reopened both edits and compared their text.
Check: Open two disposable copies, edit offline and reconnect.
Docs: H084 compare the recovery instructions with the reopened result."""


class ReviewTests(unittest.TestCase):
    def test_complete(self):
        review(EXAMPLE)

    def test_bad_evidence(self):
        for text in (EXAMPLE.replace("H043", "H001"), EXAMPLE.replace("H043", "H999"),
                     EXAMPLE.replace("H084", "H080"), EXAMPLE.split("Docs:")[0],
                     EXAMPLE.replace("Before:", "After:"), EXAMPLE.replace("Check:", "")):
            with self.subTest(text=text), self.assertRaises(ValueError):
                review(text)


if __name__ == "__main__":
    unittest.main()
