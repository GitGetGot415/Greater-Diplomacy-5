"""An example mod. documentation/modding/MODDING.md explains each part."""

from modding import add_button, after, on, saved_data, show_message


@on("turn_ended")
def count_turn(context):
    # The game saves this dictionary with the game.
    data = saved_data(context)
    data["turns"] = data.get("turns", 0) + 1


@on("map_loaded")
def report(game):
    print(f"Campaign Diary has seen {saved_data(game).get('turns', 0)} turns of this game.")


@on("screen_built")
def add_diary_button(screen):
    if type(screen).__name__ == "Credits":
        add_button(screen, 40, 640, "Campaign Diary",
                   lambda: show_message("Campaign Diary", "This mod counts the turns of each game."), width=240)


@after("data.queries.tech.get_unmodified_research_points")
def double_research(points, *args, **kwargs):
    return points * 2
