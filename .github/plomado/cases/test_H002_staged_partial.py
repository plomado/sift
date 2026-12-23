"""Offline contract probe for staged share-home storage, partial indexing, and selectable attributes (H002)."""

import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[3]


class StagedPartialContractTest(unittest.TestCase):
    def test_contracts_include_staged_partial_and_attributes(self):
        cli = json.loads((ROOT / "contracts/cli.json").read_text(encoding="utf8"))
        errs = json.loads((ROOT / "contracts/errors.json").read_text(encoding="utf8"))
        gflags = {f["name"] for f in cli["global_flags"]}
        self.assertIn("--storage", gflags)
        self.assertIn("--work-dir", gflags)
        self.assertEqual(cli["storage_modes"], ["local", "staged"])
        self.assertEqual(cli["arbitrary_regular_files_media"], "other")
        self.assertEqual(cli["attributes"]["none_mode"], "none")
        self.assertIn("photo", cli["attributes"]["scopes"])
        self.assertIn("pdf", cli["attributes"]["scopes"])
        self.assertEqual(cli["attributes"]["applicability"]["txt"], ["metadata", "native_text"])
        self.assertIn("visual_embed", cli["attributes"]["applicability"]["photo"])
        self.assertIn("metadata", cli["attributes"]["implemented"])
        self.assertIn("ocr", cli["attributes"]["implemented"])
        self.assertIn("visual_embed", cli["attributes"]["implemented"])
        for u in ("objects", "summary_plain", "summary_deep"):
            self.assertIn(u, cli["attributes"]["unsupported"])
        self.assertIn("audio_transcript", cli["attributes"]["optional_probationary"])
        self.assertIn("--plugin-dir", gflags)
        cmds = {c["name"]: c for c in cli["commands"]}
        self.assertIn("plugins", cmds)
        self.assertIn("asset", cmds)
        self.assertIn("logs", cmds)
        self.assertIn("logs", cmds["batch"]["supported_ops"])
        self.assertIn("plugins", cmds["batch"]["supported_ops"])
        self.assertEqual(cli["limits"]["max_log_limit"], 500)
        idx_args = " ".join(cmds["index"]["args"])
        for flag in ("--file", "--attributes", "--plugins", "--min-size", "--sort", "--max-files", "--no-prune", "--allow-home-in-root", "--subdir", "--exclude", "--all-files", "--debug"):
            self.assertIn(flag, idx_args)
        logs_args = " ".join(cmds["logs"]["args"])
        for flag in ("--run-id", "--level", "--after-id", "--limit", "--live"):
            self.assertIn(flag, logs_args)
        codes = {c["code"] for c in errs["codes"]}
        for required in ("CATALOG_LOCKED", "CATALOG_CORRUPT", "ATTRIBUTE_UNSUPPORTED"):
            self.assertIn(required, codes)

    def test_docs_record_smb_limits_and_migration(self):
        doc = (ROOT / "docs/interface.md").read_text(encoding="utf8")
        self.assertIn("PRAGMA journal_mode=DELETE", doc)
        self.assertIn("Single-writer only", doc)
        self.assertIn("v1/v2 → v3", doc)
        self.assertIn("runtime_logs", doc)
        self.assertIn("staged_live_workdir", doc)
        self.assertIn("incomplete_enumeration", doc)
        self.assertIn("O_NOFOLLOW | O_NONBLOCK", doc)
        self.assertIn("ATTRIBUTE_UNSUPPORTED", doc)


if __name__ == "__main__":
    unittest.main()
