"""Exercise file replacement and recovery in disposable target directories."""
from pathlib import Path
import json
import os
import tempfile
import unittest
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from player_install import deploy, restore


class InstallationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.journal = root / "installation.json"
        self.pairs = [(root / ("src-" + s), root / s) for s in ("packs.rpf", "peds_loose.ttpf")]
        for src, _ in self.pairs:
            src.write_bytes(b"new")
        self.texture = self.pairs[1][1]
        self.texture.write_bytes(b"original")

    def test_without_original_overlay(self):
        deploy(self.journal, self.pairs)
        restore(self.journal, json.loads(self.journal.read_text()))
        self.assertFalse(self.pairs[0][1].exists())
        self.assertEqual(self.texture.read_bytes(), b"original")

    def test_rolls_back_after_second_write_fails(self):
        existing = self.pairs[0][1]
        existing.write_bytes(b"other mod")
        real = os.replace
        def fail_second(src, dst):
            if Path(src).suffix == ".new" and dst == self.texture:
                raise OSError("test interrupted copy")
            return real(src, dst)
        with patch("player_install.os.replace", side_effect=fail_second), self.assertRaises(OSError):
            deploy(self.journal, self.pairs)
        self.assertEqual(existing.read_bytes(), b"other mod")
        self.assertEqual(self.texture.read_bytes(), b"original")
        self.assertFalse(self.journal.exists())

    def test_preserves_later_modification(self):
        deploy(self.journal, self.pairs)
        self.texture.write_bytes(b"changed later")
        with self.assertRaises(ValueError):
            restore(self.journal, json.loads(self.journal.read_text()))
        self.assertEqual(self.pairs[0][1].read_bytes(), b"new")
        self.assertEqual(self.texture.read_bytes(), b"changed later")
        self.assertTrue(self.journal.exists())


if __name__ == "__main__":
    unittest.main()
