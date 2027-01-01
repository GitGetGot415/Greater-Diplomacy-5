"""Export and import overwrite prompts preserve existing files and tournament state."""

import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
import zipfile


from data import constants as c
from data.multiplayer.tournament import files as tournament_files
from ui import dialogs
from ui.panels import multiplayer_host_panel
from ui.dialogs import character_select_screen, file_exchange
from tests.stub_map_screen import map_double
from data.session_state import TOURNAMENT


class ExportOverwriteTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / "source.gd5move"
        self.source.write_bytes(b"new move")
        self.downloads = self.root / "Downloads"
        self.downloads.mkdir()
        self.destination = self.downloads / "Turn_4_Player.gd5move"
        for name, patcher in (
                ("ask", mock.patch.object(dialogs, "ask_yes_no")),
                ("success", mock.patch.object(dialogs, "show_success")),
                ("error", mock.patch.object(dialogs, "show_error")),
                ("download", mock.patch.object(file_exchange, "download_file")),
                ("picker", mock.patch.object(file_exchange.pickers, "open_file_browser",
                                            side_effect=self.pick_default)),
                ("downloads_dir", mock.patch.object(file_exchange, "downloads_dir", return_value=str(self.downloads))),
                ("web", mock.patch.object(file_exchange, "IS_WEB", False))):
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    @staticmethod
    def pick_default(_context, _title, start_dir, **kwargs):
        return kwargs["on_result"](os.path.join(start_dir, kwargs["initial_name"]))

    def export_move(self):
        return file_exchange.export_json_file(str(self.source), self.destination.name)

    def test_new_download_exports_after_choosing_a_destination(self):
        result = self.export_move()
        self.assertEqual(result, str(self.destination))
        self.assertEqual(self.destination.read_bytes(), self.source.read_bytes())
        self.ask.assert_not_called()
        self.success.assert_called_once()
        self.download.assert_not_called()
        self.assertEqual(self.picker.call_args.args[2], str(self.downloads))
        self.assertEqual(self.picker.call_args.kwargs["initial_name"], self.destination.name)

    def test_canceling_destination_selection_does_not_export_or_prompt(self):
        self.picker.side_effect = lambda *_args, **kwargs: kwargs["on_result"](None)
        self.export_move()
        self.assertFalse(self.destination.exists())
        self.ask.assert_not_called()
        self.success.assert_not_called()

    def test_export_uses_the_chosen_folder_and_filename(self):
        destination = self.root / "chosen.gd5move"
        self.picker.side_effect = lambda *_args, **kwargs: kwargs["on_result"](str(destination))
        self.export_move()
        self.assertEqual(destination.read_bytes(), self.source.read_bytes())
        self.assertFalse(self.destination.exists())

    def test_cancel_existing_download_exports_nothing(self):
        self.destination.write_bytes(b"original move")
        original_files = set(self.downloads.iterdir())
        result = self.export_move()
        self.assertIsNone(result)
        self.assertEqual(self.destination.read_bytes(), b"original move")
        self.success.assert_not_called()
        self.ask.call_args.kwargs["on_result"](False)
        self.assertEqual(self.destination.read_bytes(), b"original move")
        self.assertEqual(set(self.downloads.iterdir()), original_files)
        self.success.assert_not_called()
        self.error.assert_not_called()
        self.download.assert_not_called()

    def test_confirm_replaces_existing_download(self):
        self.destination.write_bytes(b"original move")
        self.export_move()
        self.ask.assert_called_once()
        self.assertIn(self.destination.name, self.ask.call_args.args[1])
        self.assertIn(str(self.downloads), self.ask.call_args.args[1])
        self.assertEqual(self.destination.read_bytes(), b"original move")
        self.ask.call_args.kwargs["on_result"](True)
        self.assertEqual(self.destination.read_bytes(), self.source.read_bytes())
        self.success.assert_called_once()

    def test_same_base_name_with_different_extension_is_not_a_conflict(self):
        other_file = self.destination.with_suffix(".gd5tour")
        other_file.write_bytes(b"other file")
        self.export_move()
        self.ask.assert_not_called()
        self.assertEqual(other_file.read_bytes(), b"other file")
        self.assertEqual(self.destination.read_bytes(), self.source.read_bytes())

    def test_zip_export_does_not_build_an_archive_until_confirmed(self):
        destination = self.downloads / "save.zip"
        destination.write_bytes(b"original archive")
        source_dir = self.root / "save"
        source_dir.mkdir()
        (source_dir / "fixture.txt").write_text("new archive content")
        file_exchange.export_dir_as_zip(str(source_dir), destination.stem, (".zip",))
        self.assertEqual(destination.read_bytes(), b"original archive")
        self.ask.call_args.kwargs["on_result"](True)
        with zipfile.ZipFile(destination) as archive:
            self.assertEqual(archive.read("fixture.txt"), b"new archive content")
        self.success.assert_called_once()

    def test_zip_export_inside_the_source_does_not_include_itself(self):
        source = self.root / "save"
        source.mkdir()
        (source / "meta.json").write_text('{"name": "fixture"}')
        destination = source / "export.zip"
        self.picker.side_effect = lambda *_args, **kwargs: kwargs["on_result"](str(destination))
        file_exchange.export_dir_as_zip(str(source), "export", (".zip",))
        with zipfile.ZipFile(destination) as archive:
            self.assertEqual(archive.namelist(), ["meta.json"])

    def test_canceling_a_missing_default_download_folder_creates_nothing(self):
        missing = self.root / "missing-downloads"
        self.downloads_dir.return_value = str(missing)
        self.picker.side_effect = lambda *_args, **kwargs: kwargs["on_result"](None)
        self.export_move()
        self.assertFalse(missing.exists())

    def test_confirming_a_missing_default_download_folder_creates_it(self):
        missing = self.root / "missing-downloads"
        self.downloads_dir.return_value = str(missing)
        self.export_move()
        self.assertEqual((missing / self.destination.name).read_bytes(), self.source.read_bytes())

    def test_error_after_confirmation_does_not_report_success(self):
        self.destination.write_bytes(b"original move")
        self.export_move()
        self.source.unlink()
        self.ask.call_args.kwargs["on_result"](True)
        self.error.assert_called_once()
        self.success.assert_not_called()
        self.assertEqual(self.destination.read_bytes(), b"original move")

    def test_web_export_waits_for_android_before_reporting_success(self):
        destination = self.root / "save.zip"
        with mock.patch.object(file_exchange, "IS_WEB", True):
            file_exchange.export_file(str(destination), lambda path: Path(path).write_bytes(b"archive"))
        self.success.assert_not_called()
        callback = self.download.call_args.kwargs["on_result"]
        callback("saved", "")
        self.success.assert_called_once()
        self.error.assert_not_called()

    def test_web_export_cancel_and_failure_do_not_report_success(self):
        destination = self.root / "save.zip"
        with mock.patch.object(file_exchange, "IS_WEB", True):
            file_exchange.export_file(str(destination), lambda path: Path(path).write_bytes(b"archive"))
        callback = self.download.call_args.kwargs["on_result"]
        callback("cancelled", "")
        self.success.assert_not_called()
        self.error.assert_not_called()
        callback("error", "Document is read-only")
        self.success.assert_not_called()
        self.error.assert_called_once()

    def test_image_write_errors_are_reported_after_choosing_a_destination(self):
        produce = mock.Mock(side_effect=file_exchange.pygame.error("Cannot write PNG"))
        file_exchange.export_file("portrait.png", produce)
        self.error.assert_called_once()
        self.success.assert_not_called()

    def test_web_confirmation_checks_virtual_file_before_producing_or_downloading(self):
        produce = mock.Mock()
        for answer in (False, True):
            with self.subTest(answer=answer), mock.patch.object(file_exchange, "IS_WEB", True), \
                    mock.patch.object(file_exchange.os.path, "lexists", return_value=True) as exists:
                produce.reset_mock()
                self.download.reset_mock()
                self.success.reset_mock()
                file_exchange.export_file(self.destination.name, produce)
                self.assertTrue(exists.called)
                produce.assert_not_called()
                self.download.assert_not_called()
                self.ask.call_args.kwargs["on_result"](answer)
                self.assertEqual(produce.call_count, int(answer))
                self.assertEqual(self.download.call_count, int(answer))
                self.success.assert_not_called()
                if answer:
                    self.download.call_args.kwargs["on_result"]("downloaded", "")
                self.assertEqual(self.success.call_count, int(answer))

    def test_host_cancel_preserves_pending_keys_and_submissions(self):
        host = map_double(
            time_manager=SimpleNamespace(total_turns=4),
            multiplayer_tournament_dir=str(self.downloads),
            multiplayer_master_key="host-key", multiplayer_keys_dict={"Player": "player-key"},
            multiplayer_pending_key_regen={"Player"},
            multiplayer_protected_countries={"Player"}, submitted_moves={"Player"},
            show_feedback=mock.Mock())
        destination = self.downloads / "Turn_4_Host.gd5tour"
        destination.write_bytes(b"original tournament")
        with mock.patch.object(tournament_files, "export_tournament") as exporter:
            multiplayer_host_panel.export_next_turn(host)
            exporter.assert_not_called()
            self.ask.call_args.kwargs["on_result"](False)
            exporter.assert_not_called()
        self.assertEqual(destination.read_bytes(), b"original tournament")
        self.assertEqual(host.session.multiplayer_pending_key_regen, {"Player"})
        self.assertEqual(host.session.multiplayer_keys_dict, {"Player": "player-key"})
        self.assertEqual(host.session.multiplayer_protected_countries, {"Player"})
        self.assertEqual(host.session.submitted_moves, {"Player"})
        host.show_feedback.assert_not_called()

    def test_host_confirm_runs_export_before_resetting_submissions(self):
        host = map_double(
            time_manager=SimpleNamespace(total_turns=4),
            multiplayer_tournament_dir=str(self.downloads),
            multiplayer_master_key="host-key", multiplayer_keys_dict={"Player": "player-key"},
            multiplayer_protected_countries={"Player"}, submitted_moves={"Player"},
            show_feedback=mock.Mock())
        destination = self.downloads / "Turn_4_Host.gd5tour"
        destination.write_bytes(b"original tournament")

        def export(*_args):
            self.assertEqual(host.session.submitted_moves, {"Player"})
            destination.write_bytes(b"new tournament")

        with mock.patch.object(tournament_files, "export_tournament", side_effect=export) as exporter:
            multiplayer_host_panel.export_next_turn(host)
            self.ask.call_args.kwargs["on_result"](True)
            exporter.assert_called_once_with(host, str(destination), "host-key", host.session.multiplayer_keys_dict)
        self.assertEqual(destination.read_bytes(), b"new tournament")
        self.assertEqual(host.session.submitted_moves, set())
        self.assertEqual(host.session.multiplayer_protected_countries, set())
        host.show_feedback.assert_called_once()

    def test_player_export_button_waits_for_overwrite_confirmation(self):
        from screens.game.map_buttons import render_buttons
        from tests import app_harness

        game = app_harness.boot_map()
        self.addCleanup(render_buttons, game)
        player = next(country_id for country_id, data in game.world.nation_data.items()
                      if isinstance(data, dict) and data.get("is_playable"))
        turn = game.world.time_manager.total_turns
        destination = self.downloads / f"Turn_{turn}_{player}.gd5move"
        destination.write_bytes(b"original move")
        with app_harness.patch_map(game, {
                "player_country": player, "mode": TOURNAMENT,
                "multiplayer_player_key": "player-key"}), \
                mock.patch.object(c, "TOURNAMENT_SAVES_DIR", str(self.downloads)), \
                mock.patch.object(tournament_files, "export_move_file") as exporter, \
                mock.patch.object(game, "show_feedback") as feedback:
            render_buttons(game)
            game.btn_next_turn.callback()
            exporter.assert_not_called()
            self.ask.call_args.kwargs["on_result"](False)
            exporter.assert_not_called()
            feedback.assert_not_called()
            self.assertEqual(destination.read_bytes(), b"original move")
            game.btn_next_turn.callback()
            self.ask.call_args.kwargs["on_result"](True)
            exporter.assert_called_once_with(game, str(destination), "player-key")
            feedback.assert_called_once()


class ImportOverwriteTestCase(unittest.TestCase):
    """Picks self.source in the file browser and answers each yes/no prompt from self.answers."""
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "Downloads").mkdir()
        self.answers = []
        for name, patcher in (
                ("ask", mock.patch.object(dialogs, "ask_yes_no", side_effect=self.answer)),
                ("success", mock.patch.object(dialogs, "show_success")),
                ("error", mock.patch.object(dialogs, "show_error")),
                ("picker", mock.patch.object(file_exchange.pickers, "open_file_browser",
                                            side_effect=lambda *_args, **kwargs: kwargs["on_result"](str(self.source))))):
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    def answer(self, title, _message, on_result=None, *_args, **kwargs):
        (on_result or kwargs["on_result"])(self.answers.pop(0))

    def patch(self, target, attribute, value):
        patcher = mock.patch.object(target, attribute, value)
        patcher.start()
        self.addCleanup(patcher.stop)


class ModImportTests(ImportOverwriteTestCase):
    def setUp(self):
        super().setUp()
        self.mods = self.root / "mods"
        self.source = self.root / "Downloads" / "New.gd5mod"
        self.write_archive({"mod.json": "{}", "code/main.py": "VALUE = 1"})
        self.dest = self.mods / "New"
        self.patch(file_exchange.mod_loader, "mod_folders",
                   lambda: sorted(path.parent.name for path in self.mods.glob("[!.]*/mod.json")))
        self.patch(c, "MODS_DIR", str(self.mods))
        self.patch(file_exchange.mod_loader, "MODS_DIR", str(self.mods))
        self.patch(file_exchange.mod_loader, "STATE_PATH", str(self.mods / "enabled_mods.json"))

    def write_archive(self, files):
        with zipfile.ZipFile(self.source, "w") as archive:
            for name, text in files.items():
                archive.writestr(name, text)

    def add_old_mod(self):
        self.dest.mkdir(parents=True)
        (self.dest / "mod.json").write_text('{"description": "Old"}')
        file_exchange.mod_loader.set_mod_enabled("New", True)
        file_exchange.mod_loader.set_mod_sandboxed("New", False)

    def manifest(self, folder="New"):
        return file_exchange.mod_loader.read_mod(str(self.mods / folder)).manifest

    def folders(self):
        return file_exchange.mod_loader.mod_folders()

    def test_every_import_warns_before_the_player_picks_a_file(self):
        for installed in (False, True):
            with self.subTest(installed=installed):
                if installed:
                    self.add_old_mod()
                self.ask.reset_mock()
                self.answers = [False]
                file_exchange.import_mod(None)
                self.ask.assert_called_once()
                self.picker.assert_not_called()

    def test_a_mod_with_code_asks_again_and_starts_off(self):
        self.answers = [True, True]
        file_exchange.import_mod(None)
        self.assertEqual(self.ask.call_count, 2)
        self.assertEqual(self.folders(), ["New"])
        self.assertFalse(file_exchange.mod_loader.is_mod_enabled("New"))
        self.success.assert_called_once()

    def test_refusing_code_imports_nothing(self):
        self.answers = [True, False]
        file_exchange.import_mod(None)
        self.assertFalse(self.dest.exists())

    def test_a_mod_without_code_imports_without_the_code_warning(self):
        self.write_archive({"tweak/mod.json": "{}", "tweak/data/rules.json": "{}"})
        self.answers = [True]
        file_exchange.import_mod(None)
        self.ask.assert_called_once()
        self.assertEqual(self.folders(), ["New"])

    def test_a_javascript_mod_asks_again_without_the_python_warning(self):
        self.write_archive({"tweak/mod.json": "{}", "tweak/code/main.js": ""})
        for answer, folders in ((False, []), (True, ["New"])):
            self.answers = [True, answer]
            file_exchange.import_mod(None)
            self.assertIn("JavaScript", self.ask.call_args.args[1])
            self.assertNotIn("Python", self.ask.call_args.args[1])
            self.assertEqual(self.folders(), folders)

    def test_an_archive_that_is_not_a_mod_is_refused(self):
        self.write_archive({"map_data.json": "{}"})
        self.answers = [True]
        file_exchange.import_mod(None)
        self.error.assert_called_once()
        self.assertFalse(self.dest.exists())

    def test_canceling_overwrite_keeps_the_old_mod_and_its_settings(self):
        self.add_old_mod()
        self.answers = [True, True, None]
        file_exchange.import_mod(None)
        self.assertEqual(self.ask.call_count, 3)
        self.assertEqual(self.manifest()["description"], "Old")
        self.assertTrue(file_exchange.mod_loader.is_mod_enabled("New"))
        self.assertFalse(file_exchange.mod_loader.is_mod_sandboxed("New"))
        self.success.assert_not_called()

    def test_confirmed_overwrite_replaces_the_mod_off_and_sandboxed(self):
        self.add_old_mod()
        self.answers = [True, True, True]
        file_exchange.import_mod(None)
        self.assertNotIn("description", self.manifest())
        self.assertFalse(file_exchange.mod_loader.is_mod_enabled("New"))
        self.assertTrue(file_exchange.mod_loader.is_mod_sandboxed("New"))
        self.success.assert_called_once()

    def test_a_numbered_copy_keeps_the_old_mod(self):
        self.add_old_mod()
        self.answers = [True, True, False]
        file_exchange.import_mod(None)
        self.assertEqual((self.manifest()["description"], self.folders()), ("Old", ["New", "New-1"]))

    def test_the_folder_gets_the_name_of_the_archive_and_not_a_name_in_mod_json(self):
        self.write_archive({"folder/mod.json": '{"name": "Old Name", "author": "Someone"}'})
        self.source = self.source.replace(self.source.with_name("Flame Tank.gd5mod"))
        self.answers = [True]
        file_exchange.import_mod(None)
        self.assertEqual((self.folders(), self.manifest("Flame Tank")["author"]), (["Flame Tank"], "Someone"))

    def test_an_archive_name_in_other_letter_case_replaces_the_installed_mod(self):
        self.add_old_mod()
        self.source.unlink()
        self.source = self.source.with_name("NEW.gd5mod")
        self.write_archive({"mod.json": "{}"})
        self.answers = [True, True]
        file_exchange.import_mod(None)
        self.assertEqual((self.folders(), self.manifest()), (["New"], {}))

    def test_an_exported_mod_imports_again(self):
        self.write_archive({"mod.json": "{}", "data/rules.json": '{"RATIFICATION_TURNS": 3}'})
        self.answers = [True]
        file_exchange.import_mod(None)
        self.source.unlink()
        file_exchange.export_mod("New")
        self.answers = [True, True]
        file_exchange.import_mod(None)
        mod = file_exchange.mod_loader.read_mod(str(self.dest))
        self.assertEqual(mod.data, {"rules": {"RATIFICATION_TURNS": 3}})
        self.assertEqual(mod.manifest["game_version"], c.GAME_VERSION)


class ZipImportOverwriteTests(ImportOverwriteTestCase):
    def setUp(self):
        super().setUp()
        self.saves = self.root / "saves"
        self.old = self.saves / "Campaign"
        self.old.mkdir(parents=True)
        (self.old / "map_data.json").write_text("old")
        (self.old / "history.json.gz").write_text("old history")
        self.source = self.root / "Downloads" / "Campaign.zip"
        with zipfile.ZipFile(self.source, "w") as archive:
            archive.writestr("Campaign/map_data.json", "new")
        self.reload = mock.Mock()
        self.extensions = c.SAVE_ARCHIVE_EXTENSIONS

    def import_zip(self, *answers):
        self.answers = list(answers)
        file_exchange.import_zip_to_dir(None, str(self.saves), self.extensions, self.reload)

    def folder(self, path):
        return {item.name: item.read_text() for item in path.iterdir()}

    def write_archive_that_fails_midway(self):
        """map_data.json unpacks, then the next entry fails its CRC check."""
        with zipfile.ZipFile(self.source, "w") as archive:
            archive.writestr("Campaign/map_data.json", "new")
            archive.writestr("Campaign/history.json.gz", "intact")
        self.source.write_bytes(self.source.read_bytes().replace(b"intact", b"broken"))

    def test_new_name_imports_without_a_prompt(self):
        self.source = self.source.rename(self.source.with_name("Fresh.zip"))
        self.import_zip()
        self.ask.assert_not_called()
        self.assertEqual(self.folder(self.saves / "Fresh"), {"map_data.json": "new"})
        self.reload.assert_called_once()

    def test_each_archive_type_exports_and_imports_again(self):
        for extensions in (c.SAVE_ARCHIVE_EXTENSIONS, c.MAP_ARCHIVE_EXTENSIONS):
            for extension in extensions:
                with self.subTest(extension=extension):
                    self.source = self.root / "Downloads" / f"{extensions[0][1:]} as {extension[1:]}{extension}"
                    self.extensions = extensions
                    file_exchange.export_dir_as_zip(str(self.old), self.source.stem, extensions)
                    self.import_zip()
                    self.assertEqual(self.folder(self.saves / self.source.stem), self.folder(self.old))
        self.error.assert_not_called()

    def test_archive_entry_paths_cannot_leave_the_import_folder(self):
        # Relative and absolute entry names that resolve into self.root would escape the import folder.
        self.source = self.source.rename(self.source.with_name("Fresh.zip"))
        with zipfile.ZipFile(self.source, "w") as archive:
            for name in ("../../parent.txt", "nested/../../../nested.txt", (self.root / "absolute.txt").as_posix(), "map_data.json"):
                archive.writestr(name, "x")
        self.import_zip()
        self.assertTrue(self.success.called or self.error.called)
        allowed = (self.source.parent, self.old, self.saves / "Fresh")
        outside = [path for path in self.root.rglob("*") if path.is_file() and not any(path.is_relative_to(folder) for folder in allowed)]
        self.assertEqual(outside, [])

    def test_overwrite_replaces_the_folder_without_mixing_old_files(self):
        self.import_zip(True)
        self.assertEqual(self.folder(self.old), {"map_data.json": "new"})
        self.assertEqual([item.name for item in self.saves.iterdir()], ["Campaign"])
        self.reload.assert_called_once()

    def test_save_copy_imports_a_numbered_folder_and_keeps_the_old_one(self):
        (self.saves / "Campaign-1").mkdir()
        self.import_zip(False)
        self.assertEqual(self.folder(self.old), {"map_data.json": "old", "history.json.gz": "old history"})
        self.assertEqual(self.folder(self.saves / "Campaign-2"), {"map_data.json": "new"})

    def test_cancel_changes_nothing(self):
        self.import_zip(None)
        self.assertEqual(sorted(item.name for item in self.saves.iterdir()), ["Campaign"])
        self.assertEqual(self.folder(self.old), {"map_data.json": "old", "history.json.gz": "old history"})
        self.reload.assert_not_called()
        self.success.assert_not_called()

    def test_bad_archive_overwrite_keeps_the_old_folder(self):
        self.write_archive_that_fails_midway()
        self.import_zip(True)
        self.error.assert_called_once()
        self.assertEqual([item.name for item in self.saves.iterdir()], ["Campaign"])
        self.assertEqual(self.folder(self.old), {"map_data.json": "old", "history.json.gz": "old history"})
        self.reload.assert_not_called()

    def test_bad_archive_with_a_new_name_leaves_no_partial_folder(self):
        self.source = self.source.rename(self.source.with_name("Fresh.zip"))
        self.write_archive_that_fails_midway()
        self.import_zip()
        self.error.assert_called_once()
        self.assertEqual([item.name for item in self.saves.iterdir()], ["Campaign"])
        self.reload.assert_not_called()

    def test_unreadable_archive_reports_an_error_before_any_prompt(self):
        self.source.write_bytes(b"not a zip")
        self.import_zip()
        self.error.assert_called_once()
        self.ask.assert_not_called()

    def test_large_archive_imports_only_after_the_player_confirms(self):
        self.source = self.source.rename(self.source.with_name("Fresh.zip"))
        self.patch(file_exchange, "MAX_IMPORT_ZIP_BYTES", 2)
        for choice in (False, True):
            with self.subTest(choice=choice):
                self.import_zip(choice)
                self.assertEqual(self.ask.call_args.args[0], "Large Archive")
                self.assertIn("3 B", self.ask.call_args.args[1])
                self.assertEqual((self.saves / "Fresh").exists(), choice)
        self.reload.assert_called_once()

    def test_large_archive_warning_comes_before_the_overwrite_prompt(self):
        self.patch(file_exchange, "MAX_IMPORT_ZIP_BYTES", 2)
        self.import_zip(True, True)
        self.assertEqual([call.args[0] for call in self.ask.call_args_list], ["Large Archive", "Folder Already Exists"])
        self.assertEqual(self.folder(self.old), {"map_data.json": "new"})


class PortraitImportOverwriteTests(ImportOverwriteTestCase):
    def setUp(self):
        super().setUp()
        self.patch(file_exchange, "CHARACTERS_DIR", str(self.root / "characters"))
        self.dest = self.root / "characters" / file_exchange.CUSTOM_SUBDIR / "face.png"
        self.dest.parent.mkdir(parents=True)
        self.dest.write_bytes(b"old face")
        self.source = self.root / "Downloads" / "face.png"
        self.source.write_bytes(b"new face")
        self.imported = mock.Mock()

    def test_cancel_keeps_the_old_portrait(self):
        self.answers = [False]
        file_exchange.import_character_portrait(None, self.imported)
        self.assertEqual(self.dest.read_bytes(), b"old face")
        self.assertEqual([item.name for item in self.dest.parent.iterdir()], ["face.png"])
        self.imported.assert_not_called()

    def test_overwrite_replaces_the_portrait_and_its_thumbnail(self):
        self.answers = [True]
        file_exchange.import_character_portrait(None, self.imported)
        self.assertEqual(self.dest.read_bytes(), b"new face")
        rel_path = f"{file_exchange.CUSTOM_SUBDIR}/face.png"
        self.imported.assert_called_once_with(rel_path)
        picker = SimpleNamespace(_thumbnails={rel_path: "old thumbnail", "Other.png": "kept"}, refresh_ui=mock.Mock())
        with mock.patch.object(character_select_screen, "discover_character_images", return_value=[rel_path]):
            character_select_screen.CharacterSelectScreen._on_custom_imported(picker, rel_path)
        self.assertEqual(picker._thumbnails, {"Other.png": "kept"})


if __name__ == "__main__":
    unittest.main()
