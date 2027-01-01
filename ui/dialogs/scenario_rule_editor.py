"""Select parameters for a scenario rule with the existing game pickers."""

import pygame

import data.constants as c
from data import queries
from map_logic import politics, scenario_options, scenario_rules
from screens.game import research
from ui import dialogs
from ui.dialogs import pickers, province_picker
from ui.dialogs.checkbox_list_screen import CheckboxItem, SectionHeader
from ui.dialogs.list_select_screen import ListSelectScreen
from ui.navigation import screen_runner


DEFAULT_COLOR = (150, 150, 150)


def choose_option(parent, title, prompt, items, select, back, *, redraw, is_enabled=None):
    picked = []
    redraw()
    screen = ListSelectScreen(parent, title, prompt, items, picked.append, is_enabled=is_enabled)

    def closed():
        if picked:
            select(picked[0])
        elif back is not None:
            back()

    screen_runner._run_pygame_sub_screen(parent, screen, on_done=closed)


def edit_fields(map_screen, country_id, rule, entry, save, back, *, choose, redraw):
    revised = {}
    # Research nodes already identify both the technology and the level.
    fields = tuple(field for field in rule.fields if field != "level" or "technology" not in rule.fields)

    def needed(field):
        if field == "maximum":
            return revised["operator"] == scenario_rules.BETWEEN
        if field == "every":
            return len(revised.get("provinces") or revised.get("countries")) > 1
        return True

    def edit(index):
        while index < len(fields) and not needed(fields[index]):
            revised.pop(fields[index], None)
            index += 1
        if index == len(fields):
            save({field: value for field, value in revised.items() if value is not None or field not in rule.optional_fields})
            return
        field = fields[index]
        empty_choice = scenario_options.empty_choice(rule, field)
        label = scenario_options.FIELD_LABELS[field]
        initial = revised.get(field, entry.get(field))

        def go_back():
            earlier = [step for step in range(index) if needed(fields[step])]
            if earlier:
                edit(earlier[-1])
            else:
                back()

        def accept(value):
            if value is None and not empty_choice:
                go_back()
            else:
                revised[field] = value
                edit(index + 1)

        if field == "technology":
            def select_node(node):
                if node is None:
                    go_back()
                else:
                    revised["technology"], revised["level"] = node
                    edit(index + 1)

            level = revised.get("level", entry.get("level"))
            research.pick_research_node(map_screen, select_node, country_id=country_id,
                                        initial=(initial, level) if initial is not None else None)
        elif field == "provinces":
            def select_provinces(ids):
                if not ids:
                    go_back()
                    return
                revised["provinces"] = list(ids)
                edit(index + 1)

            previous = revised if "provinces" in revised else entry
            province_picker.pick_provinces(map_screen, select_provinces, initial_ids=scenario_options.province_ids(previous),
                                           multiple=True, include_water=rule.includes_water, allow_empty=False)
        elif field == "countries":
            pickers.open_checkbox_list(map_screen, rule.label, label, _country_checkboxes(map_screen.world, initial or ()),
                                       lambda ids: accept(ids or None), show_select_all=False, searchable=True)
        elif field == "color":
            pickers.ask_color(map_screen, rule.label, tuple(initial or DEFAULT_COLOR),
                              lambda color: accept([int(part) for part in color[:3]] if color else None))
        elif field in ("flag", "portrait"):
            pickers.open_file_browser(map_screen, "Select Image", c.ASSETS_DIR, extensions=[".png", ".jpg", ".jpeg", ".bmp"],
                                      on_result=lambda path: accept(_image_text(path, field) if path else None))
        elif field == "operator":
            operators = scenario_options.condition_operators(map_screen.world, rule, revised.get("variable"))
            choose(rule.label, label, operators, accept, go_back)
        elif field == "operation":
            record = scenario_rules.script_variable(map_screen.world, revised["variable"])
            choose(rule.label, label, scenario_rules.variable_math_operators(record), accept, go_back)
        elif field == "date":
            def accept_date(value):
                if value is None or scenario_options.parse_date(value) is not None:
                    accept(value)
                else:
                    redraw()
                    dialogs.show_error("Invalid Date", "Use YYYY-MM-DD, or -YYYY-MM-DD for BC. In GD5 every month has 30 days.",
                                       on_result=lambda: edit(index))

            redraw()
            dialogs.ask_string(rule.label, "Date (YYYY-MM-DD)", accept_date,
                               initial=initial or scenario_options.date_text(map_screen.world.time_manager))
        elif field in scenario_options.NUMBER_LIMITS:
            minimum, maximum = scenario_options.NUMBER_LIMITS[field]
            redraw()
            dialogs.ask_integer(rule.label, label, accept, initial=initial, minvalue=minimum, maxvalue=maximum)
        elif field in ("value", "message"):
            redraw()
            dialogs.ask_string(rule.label, label, accept, initial=initial if initial is not None else "")
        else:
            options = field_choices(map_screen.world, field)
            if empty_choice:
                options = [(empty_choice, None), *options]
            if options and field == "unit_type" and not empty_choice:
                active = queries.get_unit_library(map_screen.world)
                choose(rule.label, label, options, accept, go_back, is_enabled=lambda item: item[1] in active)
            elif options:
                choose(rule.label, label, options, accept, go_back)
            else:
                redraw()
                dialogs.show_info(rule.label, f"No choices are available for {label.lower()}.", on_result=go_back)

    edit(0)


def _image_text(path, field):
    try:
        image = pygame.image.load(path).convert_alpha()
    except (pygame.error, OSError) as error:
        dialogs.show_error("Invalid Image", f"Could not load image: {error}")
        return None
    return queries.encode_surf_to_b64(pygame.transform.scale(image, c.PORTRAIT_SIZE if field == "portrait" else c.FLAG_SIZE))


def _country_groups(world):
    """Return picker rows for the countries that own land, and for every other country."""
    living = queries.get_living_countries(world.map_data) & world.nation_data.keys()
    others = [country for country, data in world.nation_data.items()
              if country not in living and country not in c.UNPLAYABLE_COUNTRIES and isinstance(data, dict) and data.get("name")]
    return (queries.country_picker_items(sorted(living), world.nation_data),
            queries.country_picker_items(sorted(others), world.nation_data))


def _country_checkboxes(world, selected):
    living, others = _country_groups(world)
    listed = {country for _label, country in (*living, *others)}
    others.extend((country, country) for country in selected if country not in listed)
    rows = [CheckboxItem(country, label, checked=country in selected) for label, country in living]
    if others:
        rows.append(SectionHeader("Countries Without Land"))
        rows.extend(CheckboxItem(country, label, checked=country in selected) for label, country in others)
    return rows


def field_choices(world, field):
    if field in ("country", "new_master", "source_country"):
        living, others = _country_groups(world)
        return [*living, ListSelectScreen.SEPARATOR, *others] if others else living
    if field == "released_country":
        cores = {core for province in world.map_data.values() for core in province.get("cores", [])}
        ids = sorted(cores & world.nation_data.keys())
        return queries.country_picker_items(ids, world.nation_data)
    if field == "unit_type":
        library = queries.get_unit_library()
        return queries.unit_picker_items(library, library, context=world)
    if field == "building":
        return sorted(queries.get_building_library(world))
    if field == "resource":
        return [(resource.title(), resource) for resource in c.ECON_RESOURCE_KEYS]
    if field == "axis":
        return [(axis["id"].replace("_", " ").title(), axis["id"]) for axis in politics.AXES]
    if field in scenario_options.SWITCH_LABELS:
        return [(label, value) for value, label in scenario_options.SWITCH_LABELS[field].items()]
    if field in ("request", "proposal", "name_type"):
        return [(label, value) for value, label in scenario_options.FIELD_CHOICES[field].items()]
    return sorted(scenario_rules.script_variable_names(world))
