"""Exercise the map entry point and the focus board controls."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import pygame

from data import queries
from data.multiplayer.realtime.session import MapRealtimeDriver, RealtimeConfig, RealtimeSession
from data.session_state import MAP_EDITOR
from data.state_access import BackendState
from map_logic import focus_rules, focus_trees
from screens.editors.focus_tree_editor import FocusTreeEditorScreen
from screens.editors.scripted_events_editor import _EventEditScreen
from screens.game import map_buttons, map_input
from screens.game.focus_tree import NODE_STEP
from screens.game.research import ResearchNodePicker
from tests import app_harness
from tests.stub_map_screen import map_double
from ui.dialogs import province_picker
from ui.navigation import modal_stack


TREE = {
    "survey": {"name": "Industrial Survey", "turns": 2, "position": [1, 0]},
    "grants": {"name": "Factory Grants", "turns": 2, "position": [0, 1], "prerequisites": ["survey"]},
}


class FocusTreeScreenTests(unittest.TestCase):
    def setUp(self):
        self.controller, self.surface = app_harness.boot()
        self.game = app_harness.boot_map()
        self.addCleanup(setattr, self.controller, "active_state", self.controller.active_state)

    def test_country_picker_toggle_and_player_button_share_the_world_setting(self):
        game = self.game
        self.addCleanup(map_buttons.update_button_states, game)
        with patch.object(game.world, "default_focus_tree", TREE), patch.object(game.session, "selection_mode", True), \
                patch.object(game, "pending_selection", None), patch.dict(game.world.scenario_settings, use_focus_trees=False):
            map_buttons.update_button_states(game)
            button = game.btn_setup_focus_trees
            self.assertTrue(button.visible)
            self.assertFalse(button.disabled)
            game.handle_events([pygame.event.Event(event_type, button=1, pos=button.rect.center)
                                for event_type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP)])
            self.assertTrue(focus_trees.enabled(game.world))
            game.session.selection_mode = False
            with patch.object(game, "selected_province", None):
                map_buttons.update_button_states(game)
                self.assertTrue(game.btn_gp_focus.visible)
                self.assertFalse(game.btn_gp_focus.disabled)

    def test_country_picker_keeps_the_disabled_focus_option_and_consumes_its_click(self):
        game = self.game
        self.addCleanup(map_buttons.update_button_states, game)
        with patch.object(focus_trees, "has_trees", return_value=False), patch.object(game.session, "selection_mode", True), \
                patch.object(game, "pending_selection", None), patch.dict(game.world.scenario_settings, use_focus_trees=False), \
                patch.object(map_input, "handle_map_events") as map_events:
            map_buttons.update_button_states(game)
            button = game.btn_setup_focus_trees
            self.assertTrue(button.visible)
            self.assertTrue(button.disabled)
            game.handle_events([pygame.event.Event(event_type, button=1, pos=button.rect.center)
                                for event_type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP)])
            self.assertFalse(focus_trees.enabled(game.world))
            map_events.assert_not_called()

    def test_player_can_select_and_undo_without_leaving_the_board(self):
        game = self.game
        country = game.session.player_country
        with patch.object(game.world, "default_focus_tree", TREE), patch.object(game.session, "selection_mode", False), \
                patch.dict(game.world.scenario_settings, use_focus_trees=True), patch.dict(game.world.nation_data[country]):
            self.controller.active_state = game
            game.btn_gp_focus.callback()
            self.controller.flip_state()
            screen = self.controller.active_state
            self.assertIs(screen, self.controller.states["FOCUS_TREE"])
            screen.draw(self.surface)
            screen.nodes["survey"].callback()
            screen.change_focus()
            self.assertEqual(focus_trees.progress_for(game.world, country)["queued"], "survey")
            screen.change_focus()
            self.assertEqual(focus_trees.progress_for(game.world, country), {})
            screen.exit_screen()
            self.controller.flip_state()
            self.assertIs(self.controller.active_state, game)

    def test_spectator_views_a_country_and_goes_back_to_the_focus_tree_picker(self):
        game = self.game
        country = game.session.player_country
        with patch.object(game.world, "default_focus_tree", TREE), patch.object(game.session, "player_country", "Spectator"), \
                patch.dict(game.world.scenario_settings, use_focus_trees=True), \
                patch.object(modal_stack, "_stack", []):
            self.controller.active_state = game
            game.btn_gp_focus.callback()
            picker = modal_stack.active()
            item = next(item for item in picker.screen.items if item[1] == country)
            picker.screen.search_text = item[0]
            picker.screen.refresh_ui()
            picker.screen.select(item)

            board = modal_stack.active()
            screen = board.screen
            self.assertEqual(screen.country_id, country)
            self.assertFalse(screen.can_select())
            screen.change_focus()
            self.assertEqual(focus_trees.progress_for(game.world, country), {})

            back = next(button for button in screen.elements if button.callback == screen.exit_screen)
            back.callback()
            board.update()
            self.assertIs(modal_stack.active(), picker)
            self.assertEqual(picker.screen.search_text, item[0])

            picker.screen.select(item)
            board = modal_stack.active()
            board.screen.handle_back_key()
            board.update()
            self.assertIs(modal_stack.active(), picker)
            picker.screen.exit_screen()
            picker.update()
            self.assertTrue(modal_stack.active() is None)
            self.assertIs(self.controller.active_state, game)
            self.assertFalse(game.done)

    def test_map_editor_can_author_the_default_and_copy_it_to_a_country(self):
        game = self.game
        country = game.session.player_country
        with patch.object(game.world, "default_focus_tree", {}), patch.object(game.session, "mode", MAP_EDITOR), \
                patch.object(game.session, "selection_mode", False), patch.dict(game.world.nation_data[country]):
            self.controller.active_state = game
            map_buttons.update_button_states(game)
            self.assertTrue(game.btn_gp_focus.visible)
            self.assertFalse(game.btn_gp_focus.disabled)
            game.btn_gp_focus.callback()
            self.controller.flip_state()
            editor = self.controller.active_state
            self.assertIs(editor, self.controller.states["FOCUS_TREE_EDITOR"])
            editor.add_node("Survey")
            root = editor.selected
            editor.add_node("Grants")
            child = editor.selected
            editor._update_field(child, "prerequisites", [root])
            editor._update_field(child, "effects", [{"kind": "grant_resources", "resource": "materials", "quantity": 10}])
            with patch("screens.editors.focus_tree_editor.dialogs.show_error") as show_error:
                editor._update_field(root, "prerequisites", [child])
                show_error.assert_called_once()
            start = editor.nodes[child].rect.center
            end = (start[0], start[1] + NODE_STEP[1])
            editor.handle_events([
                pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=start),
                pygame.event.Event(pygame.MOUSEMOTION, pos=end, rel=(0, NODE_STEP[1])),
                pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=end),
            ])
            self.assertEqual(game.world.default_focus_tree[child]["position"][1], 1)
            editor.draw(self.surface)
            editor.select_tree(country)
            self.assertTrue(editor.inherited)
            editor.create_custom_tree()
            self.assertFalse(editor.inherited)
            editor._update_field(child, "turns", 2)
            self.assertEqual(game.world.default_focus_tree[child]["turns"], 1)
            editor.toggle_preview()
            editor.draw(self.surface)
            self.assertFalse(editor.can_edit_tree())
            self.assertEqual(editor.states[child][0], "locked")
            self.assertFalse(editor.can_select())

    def test_editor_tree_picker_lists_only_countries_with_territory(self):
        game = BackendState()
        game.session.mode = MAP_EDITOR
        game.world.nation_data = {"Present": {"is_playable": True}, "Absent": {"is_playable": True},
                                  "Neutral": {"is_playable": False}}
        game.world.map_data = {1: {"owner": "Present"}, 2: {"owner": "Neutral", "cores": ["Absent"]},
                               3: {"owner": "Unclaimed"}}
        editor = FocusTreeEditorScreen()
        editor.on_enter(SimpleNamespace(states={"MAP": game}), None)
        with patch("screens.editors.focus_tree_editor.pickers.open_listbox_selector") as picker:
            editor.pick_tree()
        entries = picker.call_args.args[3]
        self.assertEqual([country_id for _label, country_id in entries], [None, "Neutral", "Present"])

    def test_focus_editor_help_button_opens_the_shared_info_dialog(self):
        game = BackendState()
        game.session.mode = MAP_EDITOR
        editor = FocusTreeEditorScreen()
        editor.on_enter(SimpleNamespace(states={"MAP": game}), None)
        help_button = next(element for element in editor.elements if element.callback == editor.show_help)
        with patch("screens.editors.focus_tree_editor.dialogs.show_info") as show_info:
            help_button.callback()
        show_info.assert_called_once()

    def test_focus_editor_adds_a_condition_from_the_rule_picker(self):
        game = map_double(feedback_text="")
        game.session.mode = MAP_EDITOR
        focus_trees.store_tree(game.world, None, TREE)
        editor = FocusTreeEditorScreen()
        editor.on_enter(SimpleNamespace(states={"MAP": game}), None)
        with patch.object(editor, "_pick_rule_option") as pick, \
                patch("screens.editors.focus_tree_editor.dialogs.ask_integer") as number:
            editor.edit_rules("survey", "conditions", "Start Conditions", focus_rules.CONDITIONS)
            pick.call_args.args[3](None)
            pick.call_args.args[3]("resource_reserve")
            pick.call_args.args[3]("materials")
            pick.call_args.args[3]("<")
            number.call_args.args[2](15)
        self.assertEqual(game.world.default_focus_tree["survey"]["conditions"],
                         [{"kind": "resource_reserve", "resource": "materials", "operator": "<", "amount": 15}])

    def test_prerequisite_dialog_applies_mode_and_links_together(self):
        game = map_double(feedback_text="")
        game.session.mode = MAP_EDITOR
        tree = {
            "a": {"name": "A", "turns": 1, "exclusive": ["b"]},
            "b": {"name": "B", "turns": 1},
            "join": {"name": "Join", "turns": 1},
        }
        focus_trees.store_tree(game.world, None, tree)
        editor = FocusTreeEditorScreen()
        editor.on_enter(SimpleNamespace(states={"MAP": game}), None)

        with patch.object(modal_stack, "_stack", []):
            for confirm in (False, True):
                editor.edit_links("join", "prerequisites", "Prerequisites")
                modal = modal_stack.active()
                mode_label = modal.screen.extra_buttons[0][0]
                next(button for button in modal.screen.elements if button.text == mode_label).callback()
                for item in modal.screen.items:
                    modal.screen.toggle(item)
                callback = modal.screen._confirm if confirm else modal.screen.exit_screen
                next(button for button in modal.screen.elements if button.callback == callback).callback()
                modal.update()
                self.assertTrue(modal_stack.active() is None)
                if not confirm:
                    self.assertEqual(game.world.default_focus_tree, tree)

        saved = game.world.default_focus_tree["join"]
        self.assertEqual(saved["prerequisite_mode"], "any")
        self.assertEqual(saved["prerequisites"], ["a", "b"])

    def test_focus_rule_cancel_returns_one_menu_at_a_time_without_saving(self):
        game = map_double(feedback_text="")
        game.session.mode = MAP_EDITOR
        focus_trees.store_tree(game.world, None, TREE)
        editor = FocusTreeEditorScreen()
        editor.on_enter(SimpleNamespace(states={"MAP": game}), None)

        def select(value):
            modal = modal_stack.active()
            modal.screen.select(next(item for item in modal.screen.items if (item[1] if isinstance(item, tuple) else item) == value))
            modal.update()

        def cancel():
            modal = modal_stack.active()
            button = next(element for element in modal.screen.elements if element.text == "Cancel")
            button.callback()
            modal.update()

        with patch.object(modal_stack, "_stack", []):
            editor.edit_rules("survey", "conditions", "Start Conditions", focus_rules.CONDITIONS)
            select(None)
            select("resource_reserve")
            select("materials")
            select(">=")
            cancel()
            self.assertIn(">=", modal_stack.active().screen.items)
            cancel()
            self.assertIn("materials", {item[1] for item in modal_stack.active().screen.items})
            cancel()
            self.assertIn("resource_reserve", {item[1] for item in modal_stack.active().screen.items})
            cancel()
            self.assertEqual([item[1] for item in modal_stack.active().screen.items], [None])
            cancel()
            self.assertTrue(modal_stack.active() is None)
        self.assertNotIn("conditions", game.world.default_focus_tree["survey"])

    def test_editor_selects_a_research_condition_level_from_the_shared_tree(self):
        game = map_double(feedback_text="")
        game.session.mode = MAP_EDITOR
        focus_trees.store_tree(game.world, None, TREE)
        editor = FocusTreeEditorScreen()
        editor.on_enter(SimpleNamespace(states={"MAP": game}), None)
        technologies = {"fixture": {"category": "INDUSTRY", "max_lvl": 2, "years": [1930, 1940], "cost": 10}}

        with patch.object(modal_stack, "_stack", []), patch.object(queries, "get_tech_tree", return_value=technologies), \
                patch.object(editor, "draw", wraps=editor.draw) as redraw:
            editor.edit_rules("survey", "conditions", "Start Conditions", focus_rules.CONDITIONS)
            for value in (None, "research_level"):
                modal = modal_stack.active()
                modal.screen.select(next(item for item in modal.screen.items if item[1] == value))
                modal.update()
            modal = modal_stack.active()
            modal.screen.exit_screen()
            redraw.reset_mock()
            modal.update()
            redraw.assert_called_once_with(pygame.display.get_surface())
            type_menu = modal_stack.active()
            type_menu.screen.select(next(item for item in type_menu.screen.items if item[1] == "research_level"))
            type_menu.update()
            picker = modal_stack.active().screen
            self.assertIsInstance(picker, ResearchNodePicker)
            self.assertFalse(picker.can_edit)
            nodes = [element for element in picker.elements if getattr(element, "is_tech_node", False)]
            nodes[-1].callback()
            details = modal_stack.active()
            select_button = next(element for element in details.screen.elements
                                 if element.callback == details.screen.select_level)
            select_button.callback()
            details.update()
            modal_stack.active().update()
            operator_menu = modal_stack.active()
            operator_menu.screen.select(">=")
            operator_menu.update()
            self.assertTrue(modal_stack.active() is None)
        self.assertEqual(game.world.default_focus_tree["survey"]["conditions"],
                         [{"kind": "research_level", "technology": "fixture", "level": 2, "operator": ">="}])
        self.assertEqual(game.world.nation_data, {})

    def test_scripted_event_can_author_a_research_condition_with_the_same_picker(self):
        game = map_double(feedback_text="")
        game.session.mode = MAP_EDITOR
        game.world.nation_data = {"A": {"name": "Example"}}
        editor = _EventEditScreen(game, game, "A")
        technologies = {"fixture": {"category": "INDUSTRY", "max_lvl": 2, "years": [1930, 1940], "cost": 10}}

        with patch.object(modal_stack, "_stack", []), patch.object(queries, "get_tech_tree", return_value=technologies):
            next(button for button in editor.elements if button.text == "Turn Number").callback()
            type_menu = modal_stack.active()
            type_menu.screen.select(("Research Level", "research_level"))
            type_menu.update()
            next(button for button in editor.elements if button.text == "Set Options").callback()
            modal = modal_stack.active()
            self.assertIsInstance(modal.screen, ResearchNodePicker)
            nodes = [button for button in modal.screen.elements if getattr(button, "is_tech_node", False)]
            nodes[-1].callback()
            details = modal_stack.active()
            next(button for button in details.screen.elements if button.callback == details.screen.select_level).callback()
            details.update()
            modal.update()
            operator_menu = modal_stack.active()
            operator_menu.screen.select(">=")
            operator_menu.update()
            self.assertTrue(modal_stack.active() is None)
            editor.save_event()
        self.assertEqual(game.world.nation_data["A"]["scripted_events"][0]["conditions"],
                         [{"type": "research_level", "chain": "AND",
                           "rule_parameters": {"technology": "fixture", "level": 2, "operator": ">="}}])

    def test_reward_lists_edit_and_reorder_resources_and_other_rewards(self):
        game = map_double(feedback_text="")
        game.session.mode = MAP_EDITOR
        materials = {"kind": "grant_resources", "resource": "materials", "quantity": 10}
        core = {"kind": "grant_core", "provinces": [1]}
        tree = TREE | {"survey": TREE["survey"] | {"start_effects": [materials, core], "effects": [materials, core]}}
        focus_trees.store_tree(game.world, None, tree)
        editor = FocusTreeEditorScreen()
        editor.on_enter(SimpleNamespace(states={"MAP": game}), None)
        for field, title in (("start_effects", "Starting Rewards"), ("effects", "Completion Rewards")):
            with self.subTest(field=field), patch.object(editor, "_pick_rule_option") as pick, \
                    patch("screens.editors.focus_tree_editor.dialogs.ask_integer") as number:
                editor.edit_rules("survey", field, title, focus_rules.REWARDS)
                pick.call_args.args[3](None)
                pick.call_args.args[3](("remove_resources", "fuel"))
                pick.call_args.args[3](True)
                number.call_args.args[2](15)
                editor.edit_rules("survey", field, title, focus_rules.REWARDS)
                pick.call_args.args[3](0)
                pick.call_args.args[3]("edit")
                pick.call_args.args[3](False)
                number.call_args.args[2](20)
                editor.edit_rules("survey", field, title, focus_rules.REWARDS)
                pick.call_args.args[3](0)
                enabled = pick.call_args.kwargs["is_enabled"]
                self.assertFalse(enabled(("Move Up", -1)))
                self.assertTrue(enabled(("Move Down", 1)))
                pick.call_args.args[3](1)
                pick.call_args.args[3](2)
                enabled = pick.call_args.kwargs["is_enabled"]
                self.assertTrue(enabled(("Move Up", -1)))
                self.assertFalse(enabled(("Move Down", 1)))
                pick.call_args.args[3](-1)
            self.assertEqual(game.world.default_focus_tree["survey"][field], [
                core, {"kind": "remove_resources", "resource": "fuel", "percentage": True, "quantity": 15},
                materials | {"percentage": False, "quantity": 20},
            ])

    def test_transfer_reward_picker_can_select_multiple_provinces_from_any_owner(self):
        game = map_double(feedback_text="")
        game.session.mode = MAP_EDITOR
        tile = {"id": 1, "name": "Sample Province", "owner": "B"}
        second = {"id": 2, "owner": "C"}
        game.world.map_data = {1: tile, 2: second}
        game.world.id_to_province = {1: tile, 2: second}
        game.world.nation_data = {"B": {}, "C": {}}
        focus_trees.store_tree(game.world, None, TREE)
        editor = FocusTreeEditorScreen()
        editor.on_enter(SimpleNamespace(states={"MAP": game}), None)
        with patch.object(editor, "_pick_rule_option") as pick, patch.object(province_picker, "pick_provinces") as pick_map:
            editor.edit_rules("survey", "effects", "Completion Rewards", focus_rules.REWARDS)
            pick.call_args.args[3](None)
            pick.call_args.args[3]("transfer_province")
            self.assertTrue(pick_map.call_args.kwargs["multiple"])
            self.assertFalse(pick_map.call_args.kwargs["include_water"])
            pick_map.call_args.args[1]((1, 2))
            self.assertIn(("Any", None), pick.call_args.args[2])
            self.assertIn("B", {key for _, key in pick.call_args.args[2]})
            pick.call_args.args[3](None)
        self.assertEqual(game.world.default_focus_tree["survey"]["effects"],
                         [{"kind": "transfer_province", "provinces": [1, 2], "country": None}])

    def test_focus_editor_uses_multiline_box_for_description_and_single_line_for_name(self):
        game = map_double(feedback_text="")
        game.session.mode = MAP_EDITOR
        focus_trees.store_tree(game.world, None, TREE)
        editor = FocusTreeEditorScreen()
        editor.on_enter(SimpleNamespace(states={"MAP": game}), None)

        with patch.object(modal_stack, "_stack", []):
            desc_button = next(element for element in editor.elements if getattr(element, "text", None) == "Description")
            desc_button.callback()
            wrapper = modal_stack.active()
            modal = wrapper.screen
            self.assertTrue(modal.field.wrap)
            self.assertEqual(modal.lines, ["Industrial Survey"])
            modal.draw(self.surface)
            modal.handle_events([
                *(pygame.event.Event(pygame.KEYDOWN, key=ord(ch), unicode=ch, mod=0, scancode=0)
                  for ch in "Detailed focus description."),
                pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RETURN, unicode="", mod=0, scancode=0),
            ])
            wrapper.update()
            self.assertTrue(modal_stack.active() is None)
            self.assertEqual(game.world.default_focus_tree["survey"]["description"], "Detailed focus description.")

            editor.edit_text("survey", "name", "Name")
            name_wrapper = modal_stack.active()
            self.assertFalse(hasattr(name_wrapper.screen, "field"))

    def test_realtime_host_switch_updates_the_saved_world_and_lobby_rules(self):
        game = BackendState()
        config = RealtimeConfig("test", {"use_focus_trees": False}, max_players=2)
        driver = MapRealtimeDriver(game)
        driver.configure_scenario_settings(config.scenario_settings)
        session = RealtimeSession(config, ["A", "B"], "Host", driver)
        lobby = self.controller.states["REALTIME_LOBBY"]
        with patch.object(lobby, "session", session), patch.object(lobby, "server_map", game), \
                patch.object(lobby, "host_setup", SimpleNamespace(settings={})), patch.object(lobby, "elements", []):
            lobby.refresh_ui()
            button = next(element for element in lobby.elements if getattr(element, "callback", None) == lobby.toggle_focus_trees)
            self.assertTrue(button.visible)
            self.assertTrue(button.disabled)
            button.callback()
            self.assertFalse(focus_trees.enabled(game.world))

            game.world.default_focus_tree = TREE
            lobby.refresh_ui()
            button = next(element for element in lobby.elements if getattr(element, "callback", None) == lobby.toggle_focus_trees)
            self.assertFalse(button.disabled)
            for expected in (True, False):
                lobby.toggle_focus_trees()
                self.assertIs(focus_trees.enabled(game.world), expected)
                self.assertIs(session.public_state()["config"]["scenario_settings"]["use_focus_trees"], expected)

    def test_detail_panel_renders_sections_inline_resource_icons_and_scrolls(self):
        game = self.game
        country = game.session.player_country
        long_tree = {
            "root": {"name": "Industrial Survey", "turns": 1, "position": [0, 0]},
            "rival": {"name": "Agricultural Plan", "turns": 1, "position": [2, 0]},
            "deep": {
                "name": "National Mobilization and Heavy Industry Program",
                "description": "\n".join(f"Paragraph {index}: build logistics and industry." for index in range(1, 10)),
                "turns": 3,
                "position": [1, 1],
                "prerequisites": ["root"],
                "exclusive": ["rival"],
                "conditions": [{"kind": "resource_reserve", "resource": "materials", "operator": ">=", "amount": 5}],
                "start_effects": [{"kind": "grant_resources", "resource": "manpower", "quantity": 10}],
                "effects": [
                    {"kind": "grant_resources", "resource": "materials", "quantity": 25},
                    {"kind": "grant_resources", "resource": "fuel", "quantity": 15},
                ],
            },
        }
        progress = {"completed": ["root"], "active": "deep", "turns_remaining": 2,
                    "skipped_rewards": {"deep": ["Example skipped notice."]}}
        icon_surface = pygame.Surface((16, 16), pygame.SRCALPHA)
        with patch.object(game.world, "default_focus_tree", long_tree), patch.object(game.session, "selection_mode", False), \
                patch.dict(game.world.scenario_settings, use_focus_trees=True), \
                patch.dict(game.world.nation_data[country], focus_progress=progress), \
                patch("ui.widgets.ui_elements.scale_icon", return_value=icon_surface) as scaled_icon:
            self.controller.active_state = game
            game.btn_gp_focus.callback()
            self.controller.flip_state()
            screen = self.controller.active_state
            screen.select("deep")
            screen.draw(self.surface)
            self.assertTrue(screen.detail_items)
            self.assertLess(screen.details_scroll.limit, 0)
            self.assertIsNotNone(screen.details_scroll.track)
            self.assertIsNotNone(screen.details_scroll.handle)
            self.assertGreaterEqual(scaled_icon.call_count, 3)

            screen.additional_events(pygame.event.Event(pygame.MOUSEWHEEL, x=0, y=-2))
            with patch("pygame.mouse.get_pos", return_value=screen.details.center):
                screen.additional_events(pygame.event.Event(pygame.MOUSEWHEEL, x=0, y=-2))
            self.assertLess(screen.details_scroll.value, 0)
            self.assertGreaterEqual(screen.details_scroll.value, screen.details_scroll.limit)

            track_bottom = (screen.details_scroll.track.centerx, screen.details_scroll.track.bottom - 2)
            screen.additional_events(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=track_bottom))
            self.assertLess(screen.details_scroll.value, 0)
            screen.additional_events(pygame.event.Event(pygame.MOUSEBUTTONUP, button=1, pos=track_bottom))

    def test_editor_clears_detail_items_and_scroll_limit_outside_preview(self):
        game = map_double(feedback_text="")
        game.session.mode = MAP_EDITOR
        long_tree = {
            "survey": {
                "name": "Industrial Survey",
                "description": "\n".join(f"Line {index}" for index in range(30)),
                "turns": 2,
                "position": [0, 0],
            },
        }
        focus_trees.store_tree(game.world, None, long_tree)
        editor = FocusTreeEditorScreen()
        editor.on_enter(SimpleNamespace(states={"MAP": game}), None)
        self.assertEqual(editor.detail_items, [])
        self.assertEqual(editor.details_scroll.limit, 0)
        editor.toggle_preview()
        self.assertTrue(editor.detail_items)
        self.assertLess(editor.details_scroll.limit, 0)
        editor.toggle_preview()
        self.assertEqual(editor.detail_items, [])
        self.assertEqual(editor.details_scroll.limit, 0)
