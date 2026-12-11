"""Exercise file replacement and recovery in disposable target directories."""
from pathlib import Path
from types import SimpleNamespace
import json
import os
import tempfile
import unittest
from unittest.mock import patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from player_install import RPF_LOADER_DLL, deploy, install_targets, restore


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

    def test_larpcity_uninstall_restores_existing_plugin(self):
        plugin = self.journal.parent / RPF_LOADER_DLL
        plugin.write_bytes(b"prior plugin")
        source = plugin.with_suffix(".new.dll")
        source.write_bytes(b"adapted plugin")
        deploy(self.journal, self.pairs + [(source, plugin)])
        self.assertEqual(plugin.read_bytes(), b"adapted plugin")
        restore(self.journal, json.loads(self.journal.read_text()))
        self.assertEqual(plugin.read_bytes(), b"prior plugin")
        self.assertFalse(self.pairs[0][1].exists())
        self.assertEqual(self.texture.read_bytes(), b"original")


class LarpCityTargetsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.larp = root / "Larp"
        self.game = root / "Game"
        self.tools = root / "tools"
        for folder in (self.larp / "bin", self.game, self.tools):
            folder.mkdir(parents=True)
        for marker in (self.larp / "bin/larp.exe", self.larp / "bin/launch.ps1",
                       self.game / "packs.rpf", self.tools / RPF_LOADER_DLL):
            marker.touch()
        (self.larp / "game-dir.txt").write_text(str(self.game), encoding="utf-8-sig")
        self.args = SimpleNamespace(overlay=None, yes=True)

    def test_fresh_larpcity_uses_sibling_plugin_and_archive(self):
        for selected in (self.larp, self.larp / "bin", self.larp / "mods/rpf"):
            with self.subTest(selected=selected), patch("player_install.TOOLS", self.tools):
                self.assertEqual(install_targets(self.args, self.game, selected), (
                    self.larp / "mods/rpf/packs.rpf", self.larp / "mods" / RPF_LOADER_DLL))

    def test_mismatched_game_or_overlay_fails_before_installation(self):
        with patch("player_install.TOOLS", self.tools):
            with self.assertRaisesRegex(ValueError, "配置的游戏目录"):
                install_targets(self.args, self.game.with_name("OtherGame"), self.larp)
            self.args.overlay = self.game
            with self.assertRaisesRegex(ValueError, "覆盖目录"):
                install_targets(self.args, self.game, self.larp)
        self.assertFalse((self.larp / "mods").exists())


if __name__ == "__main__":
    unittest.main()
