"""Select parameters for a scenario rule with the existing game pickers."""

import data.constants as c
from data import queries
from map_logic import politics, scenario_options, scenario_rules
from screens.game import research
from ui import dialogs
from ui.dialogs import province_picker
from ui.dialogs.list_select_screen import ListSelectScreen
from ui.navigation import screen_runner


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


def edit_fields(map_screen, country_id, rule, entry, save, back, *, choose, redraw, pick_technology=None):
    """Ask for each field of a rule, then give them to save.

    pick_technology(select, initial) replaces the Research screen where there is no loaded map to show.
    """
    if pick_technology is None:
        def pick_technology(select, initial):
            research.pick_research_node(map_screen, select, country_id=country_id, initial=initial)

    revised = {}
    # Research nodes already identify both the technology and the level.
    fields = tuple(field for field in rule.fields if field != "level" or "technology" not in rule.fields)

    def edit(index):
        if index == len(fields):
            save(revised)
            return
        field = fields[index]
        allow_any = scenario_options.allows_any(rule, field)
        label = scenario_options.FIELD_LABELS[field]
        initial = revised.get(field, entry.get(field))

        def go_back():
            if index:
                edit(index - 1)
            else:
                back()

        def accept(value):
            if value is None and not allow_any:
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
            pick_technology(select_node, (initial, level) if initial is not None else None)
        elif field == "provinces":
            def select_provinces(ids):
                if not ids:
                    go_back()
                    return
                revised["provinces"] = list(ids)
                edit(index + 1)

            previous = revised if "provinces" in revised else entry
            province_picker.pick_provinces(map_screen, select_provinces, initial_ids=scenario_options.province_ids(previous),
                                           multiple=True, include_water="unit_type" in rule.fields, allow_empty=False)
        elif field == "operator":
            operators = scenario_options.condition_operators(map_screen.world, revised.get("variable"))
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
        elif field in scenario_options.NUMBER_MINIMUMS:
            maximum = c.POLITICS_MAX if field == "position" else None
            redraw()
            dialogs.ask_integer(rule.label, label, accept, initial=initial,
                                minvalue=scenario_options.NUMBER_MINIMUMS[field], maxvalue=maximum)
        elif field in ("value", "message"):
            redraw()
            dialogs.ask_string(rule.label, label, accept, initial=initial if initial is not None else "")
        else:
            options = field_choices(map_screen.world, field)
            if allow_any:
                options = [("Any", None), *options]
            if options and field == "unit_type" and not allow_any:
                active = queries.get_unit_library(map_screen.world)
                choose(rule.label, label, options, accept, go_back, is_enabled=lambda item: item[1] in active)
            elif options:
                choose(rule.label, label, options, accept, go_back)
            else:
                redraw()
                dialogs.show_info(rule.label, f"No choices are available for {label.lower()}.", on_result=go_back)

    edit(0)


def field_choices(world, field):
    if field in ("country", "enemy", "new_master"):
        ids = sorted(queries.get_living_nations(world.map_data) & world.nation_data.keys())
        return queries.country_picker_items(ids, world.nation_data)
    if field == "released_country":
        cores = {core for province in world.map_data.values() for core in province.get("cores", [])}
        ids = sorted(cores & world.nation_data.keys())
        return queries.country_picker_items(ids, world.nation_data)
    if field == "source_country":
        ids = sorted(queries.get_politically_active_nations(world.map_data, world.nation_data) & world.nation_data.keys())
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
    if field == "must_control":
        return [("Must Control", True), ("Any Owner", False)]
    if field == "percentage":
        return [("Fixed Amount", False), ("Percentage", True)]
    if field == "require_leader":
        return [("Leader Only", True), ("Any Member", False)]
    if field == "become_puppet":
        return [("Land Only", False), ("Land and Puppet", True)]
    if field == "request":
        return [(label, action) for action, label in scenario_options.DIPLOMATIC_ACTIONS.items()]
    return sorted(scenario_rules.script_variable_names(world))
