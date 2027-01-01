"""Edit the map's shared tree and country overrides on the focus board."""

from copy import deepcopy
from uuid import uuid4

import pygame

import data.constants as c
from data import queries
from map_logic import focus_rules, focus_trees
from screens.game.focus_tree import FocusTreeScreen, GAP, NODE_STEP
from ui import dialogs
from ui.dialogs import pickers, scenario_rule_editor
from ui.dialogs.checkbox_list_screen import CheckboxItem
from ui.sound_effects import play_ui_sound
from ui.widgets.ui_elements import Button, make_info_button


TOOLBAR_HEIGHT = 28
EDITOR_ROW_HEIGHT = 36
EDITOR_ROW_GAP = 7
DRAG_THRESHOLD = 6
NEW_NODE_COLUMNS = 4
FOCUS_TREE_HELP = (
    "1. Choose Default Tree for all countries that share it. For a country with its own tree, "
    "choose that country. Use Create Custom Tree to copy the default for that country.\n\n"
    "2. Select Add Focus. Drag the focus into place. Select it to set its duration and rewards.\n\n"
    "3. Open Prerequisites and choose the focuses that must be complete first. "
    "Arrows point to the focus they unlock. Use Exclusive Choices for paths that cannot both be taken.\n\n"
    "4. Add Start Conditions, Starting Rewards, or Completion Rewards. Select a comparison for numeric conditions and enter dates as YYYY-MM-DD. "
    "Select research levels on the research tree. "
    "If a reward cannot apply, the focus still completes.\n\n"
    "5. Select Preview to check the tree. Return to the map and save it. Enable Focus Trees in the country picker when you start the map."
)


class FocusTreeEditorScreen(FocusTreeScreen):
    def on_enter(self, app, previous):
        self.preview = False
        self.drag = None
        self.open_board(app.states["MAP"], None)

    def get_title(self):
        return "Focus Tree Preview" if self.preview else "Focus Tree Editor"

    def board_heading(self):
        return ""

    def can_select(self):
        return False

    def can_edit_tree(self):
        return queries.can_bulk_edit_map(self.map_screen) and not self.preview and not self.inherited

    def board_data(self):
        world = self.map_screen.world
        if self.country_id is None:
            tree = world.default_focus_tree
            self.inherited = False
        else:
            tree = focus_trees.tree_for(world, self.country_id)
            self.inherited = bool(tree and not world.nation_data[self.country_id].get("focus_tree"))
        return tree, {}, self.preview

    def refresh_ui(self):
        super().refresh_ui()
        name = self._tree_name(self.country_id)
        y = self.board.top - TOOLBAR_HEIGHT - 5
        self._button(self.board.x, y, 240, TOOLBAR_HEIGHT, name, self.pick_tree)
        self._button(self.board.right - 165, y, 165, TOOLBAR_HEIGHT, "Edit" if self.preview else "Preview", self.toggle_preview)
        info_width, info_height = c.SIZES["scenario_setting_info"]
        self.elements.append(make_info_button(self.details.right - info_width, y, self.show_help,
                                              y_offset=(TOOLBAR_HEIGHT - info_height) // 2))
        if self.can_edit_tree():
            self._button(self.board.right - 305, y, 130, TOOLBAR_HEIGHT, "Add Focus", self.ask_add_node)

    def show_help(self):
        dialogs.show_info("Focus Tree Editor Help", FOCUS_TREE_HELP, align="left")

    def _tree_name(self, country_id):
        if country_id is None:
            return "Default Tree"
        world = self.map_screen.world
        return queries.get_country_display_name(country_id, world.nation_data)

    def _button(self, x, y, width, height, label, callback, color="blue"):
        button = Button(x, y, (width, height), color, label, callback, font_preset="normal")
        button.fit_text = True
        self.elements.append(button)
        return button

    def pick_tree(self):
        world = self.map_screen.world
        country_ids = sorted(queries.get_living_countries(world.map_data) & world.nation_data.keys())
        entries = [("Default Tree", None)]
        for label, country_id in queries.country_picker_items(country_ids, world.nation_data):
            if world.nation_data[country_id].get("focus_tree"):
                source = "Custom Tree"
            else:
                source = "Uses Default" if focus_trees.tree_for(world, country_id) else "No Tree"
            entries.append((f"{label} · {source}", country_id))
        pickers.open_listbox_selector(self, "Focus Trees", "Select Tree", entries, self.select_tree)

    def select_tree(self, country_id):
        self.preview = False
        self.open_board(self.map_screen, country_id)

    def toggle_preview(self):
        self.preview = not self.preview
        self.details_scroll.value = 0
        self.refresh_ui()

    def _detail_panel(self):
        if self.preview:
            super()._detail_panel()
            return
        self.detail_items = []
        self.details_scroll.limit = 0
        if self.inherited:
            self._detail_buttons((
                ("Edit Default Tree", lambda: self.select_tree(None), "blue"),
                ("Create Custom Tree", self.create_custom_tree, "green"),
            ))
            return
        if not self.can_edit_tree() or self.selected is None:
            return
        node = self.tree[self.selected]
        node_id = self.selected
        rows = [
            (f"Name: {node['name']}", lambda: self.edit_text(node_id, "name", "Name"), "blue"),
            ("Description", lambda: self.edit_text(node_id, "description", "Description"), "blue"),
            (f"Duration: {node['turns']}", lambda: self.edit_number(node_id, "turns", "Duration in Turns", minimum=1), "blue"),
            (f"Prerequisites ({focus_trees.prerequisite_mode(node).title()}): {len(node.get('prerequisites', []))}",
             lambda: self.edit_links(node_id, "prerequisites", "Prerequisites"), "blue"),
            (f"Exclusive Choices: {len(focus_trees.exclusive_nodes(self.tree, node_id))}", lambda: self.edit_links(node_id, "exclusive", "Exclusive Choices"), "blue"),
            (f"AI Priority: {node.get('priority', 0)}", lambda: self.edit_number(node_id, "priority", "AI Priority"), "blue"),
        ]
        rows.extend((
            (f"Start Conditions: {len(node.get('conditions', []))}", lambda: self.edit_rules(node_id, "conditions", "Start Conditions", focus_rules.CONDITIONS), "blue"),
            (f"Starting Rewards: {len(node.get('start_effects', []))}", lambda: self.edit_rules(node_id, "start_effects", "Starting Rewards", focus_rules.REWARDS), "blue"),
            (f"Completion Rewards: {len(node.get('effects', []))}", lambda: self.edit_rules(node_id, "effects", "Completion Rewards", focus_rules.REWARDS), "blue"),
        ))
        rows.append(("Remove Focus", lambda: self.confirm_remove(node_id), "red"))
        if self.country_id is not None and self.map_screen.world.default_focus_tree:
            rows.append(("Use Default Tree", self.confirm_use_default, "red"))
        self._detail_buttons(rows)

    def _detail_buttons(self, rows):
        for index, (label, callback, color) in enumerate(rows):
            y = self.details.top + GAP + index * (EDITOR_ROW_HEIGHT + EDITOR_ROW_GAP)
            self._button(self.details.left + GAP, y, self.details.width - 2 * GAP, EDITOR_ROW_HEIGHT, label, callback, color)

    def _store(self, tree, selected=None):
        if not queries.can_bulk_edit_map(self.map_screen) or self.preview:
            return False
        try:
            focus_trees.store_tree(self.map_screen.world, self.country_id, tree)
        except ValueError as error:
            dialogs.show_error("Invalid Focus Tree", str(error))
            return False
        self.selected = selected
        self.refresh_ui()
        return True

    def create_custom_tree(self):
        if self.inherited:
            self._store(self.tree, self.selected)

    def ask_add_node(self):
        dialogs.ask_string("Add Focus", "Name", self.add_node, allow_empty=False, max_length=80)

    def add_node(self, name):
        if name is None or not self.can_edit_tree():
            return
        occupied = {tuple(position) for position in self.positions.values()}
        cells = ((index % NEW_NODE_COLUMNS, index // NEW_NODE_COLUMNS) for index in range(len(occupied) + 1))
        position = next(cell for cell in cells if cell not in occupied)
        node_id = uuid4().hex
        tree = self.tree | {node_id: {"name": name.strip(), "turns": 1, "position": list(position)}}
        self._store(tree, node_id)

    def edit_text(self, node_id, field, label):
        prompt = dialogs.ask_multiline_string if field == "description" else dialogs.ask_string
        message = self.tree[node_id]["name"] if field == "description" else label
        prompt(label, message, lambda value: self._update_field(node_id, field, value),
               initial=self.tree[node_id].get(field, ""), allow_empty=field != "name",
               max_length=80 if field == "name" else 500)

    def edit_number(self, node_id, field, label, minimum=None):
        dialogs.ask_integer(label, label, lambda value: self._update_field(node_id, field, value),
                            initial=self.tree[node_id].get(field, 0), minvalue=minimum)

    def edit_links(self, node_id, field, label):
        selected = (focus_trees.exclusive_nodes(self.tree, node_id) if field == "exclusive"
                    else self.tree[node_id].get(field, []))
        items = [CheckboxItem(key, node["name"], checked=key in selected)
                 for key, node in self.tree.items() if key != node_id]
        if field != "prerequisites":
            pickers.open_checkbox_list(self, label, "", items, lambda value: self._update_field(node_id, field, value),
                                       show_select_all=False)
            return

        mode = focus_trees.prerequisite_mode(self.tree[node_id])

        def mode_button():
            return focus_trees.PREREQUISITE_MODES[mode], "light_blue", toggle_mode

        def toggle_mode(screen):
            nonlocal mode
            mode = "all" if mode == "any" else "any"
            screen.extra_buttons[0] = mode_button()
            screen.refresh_ui()

        def save_prerequisites(value):
            if value is None or node_id not in self.tree or not self.can_edit_tree():
                return
            node = self.tree[node_id] | {"prerequisites": value, "prerequisite_mode": mode}
            self._store(self.tree | {node_id: node}, node_id)

        pickers.open_checkbox_list(self, label, "", items, save_prerequisites, show_select_all=False,
                                   extra_buttons=[mode_button()])

    def edit_resource_reward(self, entry, save, back):
        label = f"{entry['resource'].title()} Reward"

        def choose_type():
            types = scenario_rule_editor.field_choices(self.map_screen.world, "percentage")
            self._pick_rule_option(label, "Amount Type", types, ask_amount, back)

        def ask_amount(percentage):
            def apply(amount):
                if amount is None:
                    choose_type()
                    return
                save(entry | {"percentage": percentage, "quantity": amount} if amount else None)

            self._redraw_rule_background()
            prompt = "Percentage (0 to clear)" if percentage else "Amount (0 to clear)"
            dialogs.ask_integer(label, prompt, apply, minvalue=0, initial=entry["quantity"])

        choose_type()

    def edit_rules(self, node_id, field, title, rules):
        node = self.tree[node_id]
        entries = node.get(field, [])
        is_reward = rules is focus_rules.REWARDS
        world = self.map_screen.world
        items = [("Add", None)]
        items.extend((focus_rules.describe(world, entry, rules), index) for index, entry in enumerate(entries))

        def select(index):
            if index is None:
                show_types()
                return
            show_actions(index)

        def show_entries():
            self._pick_rule_option(title, "Select an entry", items, select)

        def show_types():
            kinds = [(rule.label, kind) for kind, rule in rules.items() if kind not in focus_rules.RESOURCE_REWARDS]
            if is_reward:
                kinds = [(f"{verb} {key.title()}", (kind, key))
                         for verb, kind in (("Grant", "grant_resources"), ("Remove", "remove_resources"))
                         for key in c.ECON_RESOURCE_KEYS] + kinds

            def add(kind):
                if isinstance(kind, tuple):
                    kind, resource = kind
                    index = next((i for i, entry in enumerate(entries)
                                  if entry["kind"] == kind and entry["resource"] == resource), None)
                    entry = ({"kind": kind, "resource": resource, "quantity": 0}
                             if index is None else entries[index])
                    self.edit_resource_reward(entry, lambda revised: save(revised, index), show_types)
                else:
                    self._edit_rule_fields(rules[kind], {"kind": kind}, save, show_types)

            self._pick_rule_option(title, "Select Type", kinds, add, show_entries)

        def show_actions(index):
            entry = entries[index]
            options = [("Edit", "edit"), ("Remove", "remove")]
            if is_reward:
                options.extend((("Move Up", -1), ("Move Down", 1)))
            else:
                options.append(("Reverse (NOT)", "negate"))

            def can_choose(item):
                choice = item[1]
                return type(choice) is not int or 0 <= index + choice < len(entries)

            def action(choice):
                if choice == "edit":
                    def save_edit(revised):
                        save(revised, index)

                    def back():
                        show_actions(index)

                    if entry["kind"] in focus_rules.RESOURCE_REWARDS:
                        self.edit_resource_reward(entry, save_edit, back)
                    else:
                        self._edit_rule_fields(rules[entry["kind"]], entry, save_edit, back)
                elif choice == "remove":
                    save(None, index)
                elif choice == "negate":
                    save({**entry, "negate": not entry.get("negate", False)}, index)
                elif 0 <= index + choice < len(entries):
                    revised = list(entries)
                    revised.insert(index + choice, revised.pop(index))
                    if self._update_field(node_id, field, revised):
                        self.edit_rules(node_id, field, title, rules)

            self._pick_rule_option(title, focus_rules.describe(world, entry, rules), options, action, show_entries,
                                   is_enabled=can_choose)

        def save(entry, index=None):
            revised = list(entries)
            if entry is None:
                if index is None:
                    return
                revised.pop(index)
            elif index is None:
                revised.append(entry)
            else:
                revised[index] = entry
            self._update_field(node_id, field, revised)

        show_entries()

    def _pick_rule_option(self, title, prompt, items, select, back=None, *, is_enabled=None):
        scenario_rule_editor.choose_option(self, title, prompt, items, select, back, redraw=self._redraw_rule_background,
                                           is_enabled=is_enabled)

    def _redraw_rule_background(self):
        # The previous modal has closed, but its frame is still on the display.
        # Draw the editor before the next dialog copies its background.
        surface = pygame.display.get_surface()
        if surface is not None:
            self.draw(surface)

    def _edit_rule_fields(self, rule, entry, save, back):
        scenario_rule_editor.edit_fields(
            self.map_screen, self.country_id, rule, entry, lambda fields: save({**focus_rules.entry_header(entry), **fields}), back,
            choose=self._pick_rule_option, redraw=self._redraw_rule_background)

    def _update_field(self, node_id, field, value):
        if value is None or node_id not in self.tree or not self.can_edit_tree():
            return False
        tree = dict(self.tree)
        if field == "exclusive":
            for key, node in tree.items():
                if node_id in node.get(field, []):
                    tree[key] = node | {field: [target for target in node[field] if target != node_id]}
        tree[node_id] = tree[node_id] | {field: value}
        return self._store(tree, node_id)

    def confirm_remove(self, node_id):
        def remove(confirmed):
            if not confirmed or not self.can_edit_tree():
                return
            tree = deepcopy(self.tree)
            tree.pop(node_id)
            for node in tree.values():
                for field in ("prerequisites", "exclusive"):
                    if node_id in node.get(field, []):
                        node[field].remove(node_id)
            self._store(tree)

        dialogs.ask_yes_no("Remove Focus", f"Remove {self.tree[node_id]['name']}?", remove)

    def confirm_use_default(self):
        dialogs.ask_yes_no("Use Default Tree", "Remove this country's custom tree?",
                           lambda confirmed: self._store({}) if confirmed else None)

    def handle_events(self, events):
        for event in events:
            if not self._handle_node_drag(event):
                super().handle_events([event])

    def cancel_pointer_input(self):
        if self.drag:
            self.drag = None
            self._position_nodes()
            self._route_links()
        super().cancel_pointer_input()

    def _handle_node_drag(self, event):
        if not self.can_edit_tree():
            return False
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1 and self.board.collidepoint(event.pos):
            for node_id, button in reversed(self.nodes.items()):
                if button.rect.collidepoint(event.pos):
                    self.drag = (node_id, event.pos, button.rect.topleft)
                    return True
        if not self.drag:
            return False
        node_id, origin, start = self.drag
        if event.type == pygame.MOUSEMOTION:
            self.nodes[node_id].rect.topleft = (start[0] + event.pos[0] - origin[0],
                                                 start[1] + event.pos[1] - origin[1])
            self._route_links()
        elif event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            self.drag = None
            delta = (event.pos[0] - origin[0], event.pos[1] - origin[1])
            if max(map(abs, delta)) < DRAG_THRESHOLD:
                play_ui_sound("click")
                self.select(node_id)
            elif self.board.collidepoint(event.pos):
                position = [self.positions[node_id][axis] + round(delta[axis] / NODE_STEP[axis]) for axis in (0, 1)]
                if position != self.positions[node_id] and position not in self.positions.values():
                    self._update_field(node_id, "position", position)
            self._position_nodes()
            self._route_links()
        return True
