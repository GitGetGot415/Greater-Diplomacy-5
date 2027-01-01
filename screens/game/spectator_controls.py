from collections import namedtuple

import data.constants as c
from data import queries
from ui.dialogs import pickers

from map_logic.diplomacy.puppet_actions import finalize_spectator_country_removal
from ui import dialogs
from map_logic.diplomacy import faction_actions, restrictions, war_actions


def force_war_menu(map_screen): 
    open_spectator_action_menu(map_screen, "WAR")

def force_peace_menu(map_screen): 
    open_spectator_action_menu(map_screen, "PEACE")


def _selected_country_for_removal(map_screen):
    if not queries.can_use_spectator_country_actions(map_screen):
        return None
    country = (map_screen.selected_province or {}).get("owner")
    return country if queries.is_playable(country, map_screen.world.nation_data) else None


def _refresh_country_removal(map_screen):
    map_screen.clear_map_unit_selection()
    map_screen.refresh_map_layers(*map_screen.ALL_MAP_LAYERS)
    map_screen.update_country_centers()
    # map_buttons imports these spectator controls before its button helpers exist.
    from screens.game import map_buttons
    map_buttons.update_button_states(map_screen)


def spec_annex_country(map_screen):
    source = _selected_country_for_removal(map_screen)
    if source is None:
        return
    source_name = queries.get_country_display_name(source, map_screen.world.nation_data)
    candidates = sorted(country for country in queries.get_living_countries(map_screen.world.map_data)
                        if country != source and queries.is_playable(country, map_screen.world.nation_data))

    def selected(target):
        if (_selected_country_for_removal(map_screen) != source
                or target not in queries.get_living_countries(map_screen.world.map_data)):
            return
        target_name = queries.get_country_display_name(target, map_screen.world.nation_data)
        if finalize_spectator_country_removal(map_screen, target, source):
            _refresh_country_removal(map_screen)
            map_screen.show_feedback(f"{source_name} annexed {target_name}.")

    pickers.open_listbox_selector(
        map_screen, f"Annex for {source_name}", "Select a country to annex immediately:",
        queries.country_picker_items(candidates, map_screen.world.nation_data), selected)


def spec_delete_country(map_screen):
    country = _selected_country_for_removal(map_screen)
    if country is None:
        return
    name = queries.get_country_display_name(country, map_screen.world.nation_data)

    def confirmed(accepted):
        if not accepted or _selected_country_for_removal(map_screen) != country:
            return
        if finalize_spectator_country_removal(map_screen, country):
            _refresh_country_removal(map_screen)
            map_screen.show_feedback(f"Deleted {name}.")

    dialogs.ask_yes_no(
        "Delete Country", f"Delete '{name}'? Its territory will become unclaimed. "
        "All its cores and units will be removed. History will remain unchanged.",
        on_result=confirmed, yes_label="Delete", no_label="Cancel")


def _spec_faction_action(map_screen, fn, verb, wants_map_data=False):
    """Applies a one-shot faction change to the selected province's owner.

    Create / leave / disband were three copies of the same six lines, differing
    only in which faction function they called, whether it wanted
    map_data, and the past-tense verb in the feedback line.
    """
    if not map_screen.selected_province: return
    source_country = map_screen.selected_province.get("owner")
    if wants_map_data:
        fn(map_screen.world.map_data, map_screen.world.nation_data, source_country)
    else:
        fn(map_screen.world.nation_data, source_country)
    map_screen.show_feedback(f"{verb} Faction: " + queries.get_country_display_name(
        source_country, map_screen.world.nation_data))
    map_screen.refresh_diplomacy_maps()

def spec_create_faction(map_screen):
    _spec_faction_action(map_screen, faction_actions.finalize_create_faction, "Created", wants_map_data=True)

def spec_leave_faction(map_screen):
    _spec_faction_action(map_screen, faction_actions.finalize_faction_leave, "Left")

def spec_disband_faction(map_screen):
    _spec_faction_action(map_screen, faction_actions.finalize_disband_faction, "Disbanded")

def spec_join_faction(map_screen):
    open_spectator_action_menu(map_screen, "JOIN_FACTION")

def spec_invite_faction(map_screen):
    open_spectator_action_menu(map_screen, "INVITE_FACTION")

#: One row per spectator force-action. `candidates` picks who may be targeted,
#: `apply` performs it, `feedback` is the confirmation line. Both used to be
#: written as separate if/elif ladders over the same action_type, which is how
#: the two got to disagree about what "playable" meant.
SpectatorAction = namedtuple("SpectatorAction", "candidates apply feedback")


def _enemies_of(map_screen, country):
    return map_screen.world.nation_data[country].get("at_war_with", [])


SPECTATOR_ACTIONS = {
    "WAR": SpectatorAction(
        lambda ms, src, living: sorted(
            n for n, d in ms.world.nation_data.items()
            if d.get("is_playable") and n != src and n in living
            and n not in _enemies_of(ms, src) and not queries.are_distant_family(src, n, ms.world.nation_data)),
        lambda ms, src, tgt: war_actions.finalize_war(ms.world.map_data, ms.world.nation_data, src, tgt),
        "Forced War: {src} vs {tgt}"),
    "PEACE": SpectatorAction(
        lambda ms, src, living: sorted(n for n in _enemies_of(ms, src) if n in living),
        lambda ms, src, tgt: war_actions.finalize_neutral(ms.world.nation_data, src, tgt),
        "Forced Peace: {src} & {tgt}"),
    "JOIN_FACTION": SpectatorAction(
        lambda ms, src, living: sorted(
            n for n in ms.world.nation_data
            if queries.is_faction_leader(n, ms.world.nation_data) and n != src
            and not restrictions.faction_rejoin_block_reason(n, src, ms.world.nation_data)),
        lambda ms, src, tgt: faction_actions.finalize_faction_join(ms.world.map_data, ms.world.nation_data, tgt, src),
        "Forced Join: {src} joined {tgt}"),
    "INVITE_FACTION": SpectatorAction(
        lambda ms, src, living: sorted(
            n for n, d in ms.world.nation_data.items()
            if d.get("is_playable") and not queries.get_country_faction(n, ms.world.nation_data) and n != src
            and not restrictions.faction_rejoin_block_reason(src, n, ms.world.nation_data)),
        lambda ms, src, tgt: faction_actions.finalize_faction_join(ms.world.map_data, ms.world.nation_data, src, tgt),
        "Forced Invite: {tgt} joined {src}"),
}

#: An unrecognised action still opens the picker but does nothing on confirm,
#: which is what the old ladders' `else` branch amounted to.
_UNKNOWN_ACTION = SpectatorAction(
    lambda ms, src, living: sorted(
        n for n, d in ms.world.nation_data.items() if d.get("is_playable") and n != src),
    None, None)


def open_spectator_action_menu(map_screen, action_type):
    if not map_screen.selected_province: return
    source_country = map_screen.selected_province.get("owner")
    if source_country in c.UNPLAYABLE_COUNTRIES: return

    if action_type == "INVITE_FACTION":
        leadership_error = queries.faction_request_leadership_error(
            source_country, "", "FACTION_INVITE", map_screen.world.nation_data)
        if leadership_error:
            map_screen.show_feedback(leadership_error)
            return

    action = SPECTATOR_ACTIONS.get(action_type, _UNKNOWN_ACTION)
    living_countries = queries.get_living_countries(map_screen.world.map_data)
    items = action.candidates(map_screen, source_country, living_countries)

    def cb(target_country):
        if action_type == "INVITE_FACTION":
            leadership_error = queries.faction_request_leadership_error(
                source_country, target_country, "FACTION_INVITE", map_screen.world.nation_data)
            if leadership_error:
                map_screen.show_feedback(leadership_error)
                return
        if action.apply:
            if action.apply(map_screen, source_country, target_country) is False:
                faction_action = "FACTION_INVITE" if action_type == "INVITE_FACTION" else "JOIN_FACTION_REQ"
                reason = restrictions.faction_request_block_reason(faction_action, source_country, target_country,
                                                                  map_screen.world.nation_data)
                map_screen.show_feedback(reason or "The action is no longer available.")
                return
            map_screen.show_feedback(action.feedback.format(
                src=queries.get_country_display_name(source_country, map_screen.world.nation_data),
                tgt=queries.get_country_display_name(target_country, map_screen.world.nation_data)))
        map_screen.refresh_diplomacy_maps()

    pickers.open_listbox_selector(
        map_screen,
        f"{action_type} for " + queries.get_country_display_name(source_country, map_screen.world.nation_data),
        f"Select Target for {action_type}:",
        queries.country_picker_items(items, map_screen.world.nation_data), cb)
