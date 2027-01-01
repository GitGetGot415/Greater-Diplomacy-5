import os
from data.multiplayer.tournament import files as tournament_files
from data import queries
from ui.dialogs import pickers
from ui.dialogs import file_exchange
import data.constants as c
from ui.dialogs.checkbox_list_screen import CheckboxItem

from ui import dialogs
from data.number_utils import count_label
def show_move_rejection(map_ref, rejection, on_result=None):
    """Show the file, country, and full rejection reason in a scrollable dialog."""

    file_name = os.path.basename(rejection["file_path"])
    country_id = rejection["country_id"]
    country = queries.get_country_display_name(country_id, map_ref.world.nation_data) if country_id else "Unknown country"
    message = f"Rejected {file_name}\nCountry: {country}\n\n{rejection['reason']}"
    dialogs.show_message(
        "Tournament Move Rejected", message, kind="warning", on_result=on_result,
        inline_parts=[(message, None)])


def load_multiplayer_moves(map_ref, on_result):
    """Multi-select move import. Answers on_result(True) when files were actually loaded."""

    def can_import():
        return (map_ref.multiplayer_host_mode
                and not map_ref.session.is_realtime)

    if not can_import():
        map_ref.show_feedback("Only the tournament host can import move files.")
        on_result(False)
        return

    def _on_files(files):
        if not files:
            on_result(False)
            return
        if not can_import():
            map_ref.show_feedback("Only the tournament host can import move files.")
            on_result(False)
            return

        summary = tournament_files.load_move_files(
            map_ref, files, map_ref.session.multiplayer_keys_dict)
        pending = iter(summary["rejections"])

        def finish():
            loaded, rejected = summary["loaded"], summary["rejected"]
            if loaded and hasattr(map_ref, "refresh_all_maps"):
                # Move imports can change cached map layers and order displays.
                map_ref.refresh_all_maps()
            detail = f"Loaded {count_label(loaded, 'move file')}. Rejected {rejected}."
            if summary["converted"]:
                detail += f" Converted {summary['converted']} from a different game version."
            map_ref.show_feedback(detail)
            on_result(bool(loaded))

        def review_next():
            rejection = next(pending, None)
            if rejection is None:
                finish()
                return
            review(rejection)

        def review(rejection, approved=frozenset()):
            """Show one rejection and offer to load a large move, a move with other mods, or a move from another game version.

            approved holds the overrides the host already accepted for this file.
            """
            file_name = os.path.basename(rejection["file_path"])
            country_id = rejection["country_id"]
            country = queries.get_country_display_name(country_id, map_ref.world.nation_data) if country_id else "Unknown country"
            override = rejection["override"]

            def after_details():
                if not rejection["overridable"] or not can_import():
                    review_next()
                    return

                def after_choice(accepted):
                    if accepted and can_import():
                        now_approved = approved | {override}
                        # Read and validate again. The file or host turn may have changed.
                        retry = tournament_files.load_move_files(
                            map_ref, [rejection["file_path"]],
                            map_ref.session.multiplayer_keys_dict,
                            accept_older_versions="version" in now_approved,
                            accept_large="size" in now_approved,
                            accept_other_mods="mods" in now_approved,
                            loaded_countries=summary["loaded_countries"])
                        if retry["loaded"]:
                            summary["rejected"] -= 1
                            for key in ("loaded", "converted"):
                                summary[key] += retry[key]
                            summary["loaded_countries"].extend(retry["loaded_countries"])
                        elif retry["rejections"]:
                            again = retry["rejections"][0]
                            if again["overridable"] and again["override"] not in now_approved:
                                # One move can need several approvals, such as a large move from another version.
                                review(again, now_approved)
                                return
                            retry_message = f"{file_name}\n\n{again['reason']}"
                            dialogs.show_message(
                                "Move Still Rejected",
                                retry_message, kind="warning", on_result=review_next,
                                inline_parts=[(retry_message, None)])
                            return
                    review_next()

                header = f"{file_name}\nCountry: {country}"
                if override == "size":
                    file_exchange.ask_load_large_file("Large Move File", f"{header}\n\n{rejection['reason']}",
                                                      after_choice, no_label="Reject")
                    return
                if override == "mods":
                    dialogs.ask_yes_no("Different Mods", f"{header}\n\n{rejection['reason']}",
                                       on_result=after_choice, yes_label="Load", no_label="Reject")
                    return
                question = ("This move was made with a different game version. Converting it can lose "
                            "choices the current version reads differently. Convert and validate it?")
                dialogs.ask_yes_no("Convert Move", f"{header}\n\n{question}",
                                   on_result=after_choice, yes_label="Convert", no_label="Reject")

            show_move_rejection(map_ref, rejection, on_result=after_details)

        review_next()

    pickers.open_file_browser(map_ref, "Select Move Files", c.TOURNAMENT_SAVES_DIR,
                              mode="open_files", extensions=[".gd5move"], on_result=_on_files)

def export_next_turn(map_ref):
    turn = map_ref.world.time_manager.total_turns

    tour_dir = map_ref.session.multiplayer_tournament_dir
    if not tour_dir and map_ref.loaded_tournament_path:
        tour_dir = os.path.dirname(map_ref.loaded_tournament_path)
    if not tour_dir:
        tour_dir = c.TOURNAMENT_SAVES_DIR

    export_path = os.path.join(tour_dir, f"Turn_{turn}_Host.gd5tour")
    master_key = map_ref.session.multiplayer_master_key
    keys_dict = map_ref.session.multiplayer_keys_dict

    if not master_key or not keys_dict:
        map_ref.show_feedback("Host keys are missing. Set up multiplayer first.")
        return

    def export(path, _overwrite):
        try:
            tournament_files.export_tournament(map_ref, path, master_key, keys_dict)
        except (OSError, ValueError) as error:
            # This also protects a tournament created by an older build before
            # the public ``Spectator`` key became reserved.
            map_ref.show_feedback(f"Tournament export blocked: {error}")
            return

        # Reset protected countries only after the export completes.
        map_ref.session.multiplayer_protected_countries = set()
        map_ref.session.submitted_moves = set()
        map_ref.show_feedback(f"Tournament exported to {path}.")

    file_exchange.choose_save_destination(export_path, export, game_state=map_ref,
                                          title="Export Tournament")

def _playable_countries(map_ref):
    """Every playable country still on the map, ordered by display name."""
    countries = queries.get_active_playable_countries(map_ref.world.map_data, map_ref.world.nation_data)
    countries.sort(key=lambda country_id: queries.get_country_display_name(country_id, map_ref.world.nation_data))
    return countries


def _country_labels(country_ids, nation_data):
    """Return picker-style labels without exposing IDs unless names collide."""
    return {country_id: label
            for label, country_id in queries.country_picker_items(country_ids, nation_data)}

def manage_players_panel(map_ref):
    """Picks which countries skip the AI this turn, and loads their move files."""
    def build_rows():
        rows = []
        countries = _playable_countries(map_ref)
        labels = _country_labels(countries, map_ref.world.nation_data)
        for country_id in countries:
            has_move = country_id in map_ref.session.submitted_moves
            rows.append(CheckboxItem(country_id, labels[country_id],
                                     checked=country_id in map_ref.session.multiplayer_protected_countries,
                                     note="Submitted" if has_move else "Waiting",
                                     note_color=(120, 230, 120) if has_move else (190, 190, 190)))
        return rows

    def on_load_moves(screen):
        load_multiplayer_moves(map_ref, lambda loaded: screen.set_items(build_rows()) if loaded else None)

    def on_skipped(skipped):
        if skipped is None:
            return

        map_ref.session.multiplayer_protected_countries = set(skipped)
        skipped_ai_count = len(skipped)
        submitted_count = len(map_ref.session.submitted_moves)

        if submitted_count > 0 and skipped_ai_count > 0:
            map_ref.show_feedback(f"{count_label(submitted_count, 'player move')} loaded; "
                                  f"{count_label(skipped_ai_count, 'country', 'countries')} set to skip AI.")
        elif skipped_ai_count > 0:
            map_ref.show_feedback(f"{count_label(skipped_ai_count, 'country', 'countries')} set to skip AI this turn.")
        elif submitted_count > 0:
            map_ref.show_feedback(f"{count_label(submitted_count, 'player move')} loaded.")
        else:
            map_ref.show_feedback("All unsubmitted countries will be controlled by AI this turn.")

    pickers.open_checkbox_list(
        map_ref, "Manage Players & Moves",
        "Load player moves, and select countries to skip (skipped countries will have AI disabled):",
        build_rows(), on_skipped, extra_buttons=[("Load Moves", "light_blue", on_load_moves)])

def manage_keys_panel(map_ref):
    """Queues which countries get a fresh player key on the next export."""
    countries = _playable_countries(map_ref)
    labels = _country_labels(countries, map_ref.world.nation_data)
    rows = [CheckboxItem(country_id, labels[country_id],
                         checked=country_id in map_ref.session.multiplayer_pending_key_regen)
            for country_id in countries]

    def on_queued(queued):
        if queued is None:
            return

        map_ref.session.multiplayer_pending_key_regen = set(queued)
        map_ref.show_feedback(f"{count_label(len(queued), 'country key')} queued for regeneration upon export.")

    pickers.open_checkbox_list(
        map_ref, "Regenerate Player Keys",
        "Select countries whose keys should be regenerated upon exporting the turn/map:",
        rows, on_queued)
