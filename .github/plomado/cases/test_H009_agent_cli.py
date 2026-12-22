"""Offline contract probe for Sift's agent-native CLI definitions (H009)."""

import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[3]


class AgentCliContractTest(unittest.TestCase):
    def test_cli_and_error_contracts_valid(self):
        cli = json.loads((ROOT / "contracts/cli.json").read_text(encoding="utf8"))
        errs = json.loads((ROOT / "contracts/errors.json").read_text(encoding="utf8"))
        names = {c["name"] for c in cli["commands"]}
        for required in (
            "guide",
            "capabilities",
            "schema",
            "examples",
            "stats",
            "search",
            "inspect",
            "similar",
            "contact-sheet",
            "batch",
        ):
            self.assertIn(required, names)
        self.assertEqual(cli["limits"]["max_contact_sheet_ids"], 36)
        self.assertEqual(cli["limits"]["max_batch_lines"], 500)
        codes = {c["code"] for c in errs["codes"]}
        for required in ("MODEL_MISSING", "WORKER_UNAVAILABLE", "INVALID_ARGS", "NOT_FOUND", "BOUNDARY_VIOLATION"):
            self.assertIn(required, codes)

    def test_skill_present_and_compact(self):
        skill = (ROOT / "skills/sift/SKILL.md").read_text(encoding="utf8")
        self.assertIn("sift guide", skill)
        self.assertIn("contact-sheet", skill)
        self.assertIn("batch", skill)
        self.assertLess(len(skill.split()), 700)


if __name__ == "__main__":
    unittest.main()
