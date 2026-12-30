# Modding Guide

A mod is a folder in `mods/`. It can change numbers, rules, text, images, and sounds, add events, and run Python code.
A mod never changes the game's own files. Turn it off to get the original game back.

There are two ways to make a mod:

- Use the Mod Maker in the game. It needs no code.
- Write the files by hand. Python code needs this.

Both ways make the same folder, so you can start in the Mod Maker and add code later.

## Make a mod in the game

1. Open **Mods** and select **Create Mod**.
2. Enter a name. The Mod Maker opens.
3. Select a tab, then an item on the left, and change it on the right.
4. Select **Save**.
5. Go back to **Mods** and select the mod's name to turn it on.
6. In the Mod Maker, select **Export** to make a `.gd5mod` file that you can share. Other players open it with **Import Mod**.

| Tab | What it changes |
| --- | --- |
| Details | The name, author, version, and description |
| Units, Buildings, Research | Numbers such as ATK, HP, cost, and construction time |
| Rules | General numbers such as the turns to ratify peace |
| Events | "When this is true, do that" events that run on every map |
| Text | What AI countries say when no language model writes the message |
| Art, Sounds | The game's images and sound effects |

A change of a unit or building applies to all its levels. To change one level, write its name in the mod's
[data files](#data-files).

**Set** gives a number a new value, **x** multiplies the game's value, and **+** adds to it.
Prefer **x** and **+**. They still work when an update changes the game's value.

While you play a game that is not multiplayer, Production shows an **Edit** button for each unit and building.
It opens the mod that you opened last in the Mod Maker, if that mod is on.

Changed art and sounds need a restart. The other tabs apply at once, except in a game that you loaded before the change.
That game uses them after you load it again. **Save** from an **Edit** button changes the open game at once.

## The files of a mod

```text
mods/strong_infantry/
    mod.json          the name and other details
    data/             changes to numbers, rules, text, and events
    assets/           images and sounds that replace the game's files
    code/main.py      Python code
```

Only `mod.json` is necessary. The folder name is the mod's ID. A `.gd5mod` file is a ZIP file of this folder.

This folder has two complete examples. Copy one into `mods/` to use it:

- [strong_infantry](examples/strong_infantry) changes data and has no code.
- [campaign_diary](examples/campaign_diary) uses Python.

### mod.json

| Key | Meaning |
| --- | --- |
| `name` | Necessary. The name on the Mods screen |
| `author`, `version`, `description` | Text for the Mods screen |
| `sandbox` | `"auto"` follows the player's choice, `"on"` always restricts the mod, and `"off"` asks the player to make it Unrestricted |
| `cosmetic` | `true` when the mod's code changes only what one player sees or hears. See [Multiplayer](#multiplayer) |

Export adds `game_version` and `targets`. The game uses them to find code that changed since you made the mod.

### Data files

Each file in `data/` lists only what the mod changes:

```json
{"Infantry": {"attack": {"multiply": 1.2}, "cost_materials": {"add": 50}}}
```

| File | Its names |
| --- | --- |
| `units.json` | A family such as `Infantry`, or one level such as `Flintlock Infantry I` |
| `buildings.json` | A family or one level |
| `research.json` | A technology in `data/json/research_template.json` |
| `rules.json` | A rule in `RULES` in `data/mod_changes.py` |
| `text.json` | A key in `data/json/ai_responses.json` |
| `events.json` | An ID that you choose for each event. Saved games contain it, so do not change it |

A change is a value, or an object with `set`, `multiply`, and `add`. `multiply` runs before `add`.
A dot reads a value inside another value, such as `unit_training.health`.
A change of one level runs after a change of its family.

Changes apply in this order: the game's values, then each mod in the order of the folder names, then the settings of the map.
The game skips a change that does not fit and names it on the Mods screen.

Text can use only the names in braces that the game's own line uses, such as `{target}`.

The Events tab writes `events.json`. A `country` of `""` means that every country runs the event.
Conditions and actions that need the provinces or variables of one map are not available.
A scenario that turns off scripted events also turns off mod events.

### Images and sounds

A file in `assets/` replaces the game's file with the same path. The path is the one in a released game, without
`assets/local/` or `assets/Global-Assets/`. For example, `assets/images/Stack.png` in a mod replaces the Stack icon.

Images are PNG files. A sound can be a WAV, MP3, or OGG file, also when the game's own file has another extension.
When several mods replace one file, the last mod wins.

## Python mods

The game runs `code/main.py` once at the start. The code can import any part of the game, and the `modding` module.
Other files in `code/` are available with relative imports, such as `from .helpers import total`.

Code changes need a restart.

### Answer an event of the game

```python
from modding import on

@on("turn_ended")
def report(context):
    print("The turn ended.")
```

| Event | Argument | When |
| --- | --- | --- |
| `game_started` | the controller | The main menu is ready |
| `map_loaded` | the map | A scenario or save finished loading |
| `game_saved` | the map, the folder | The game wrote a save or a scenario |
| `turn_started` | the context | Before AI countries plan |
| `combat_started` | the context | Orders are final. Movement and combat are next |
| `combat_ended` | the context | Movement and combat are complete |
| `economy_ended` | the context | Income, costs, and research are complete |
| `turn_ended` | the context | Every rule of the turn is complete |
| `screen_built` | the screen | A screen made its buttons |

The game keeps these names, so prefer an event to a changed function. The context and the map both have `world`,
which contains `nation_data` and `map_data`.

### Change a function of the game

```python
from modding import after

@after("data.queries.tech.get_unmodified_research_points")
def double_research(points, *args, **kwargs):
    return points * 2
```

| Decorator | What your function receives | What it does |
| --- | --- | --- |
| `@before` | The arguments | Runs first |
| `@after` | The result, then the arguments | Runs last. A returned value replaces the result, and `None` keeps it |
| `@wrap` | The original function, then the arguments | Runs in place of the function, and can call it |
| `@replace` | The arguments | Runs in place of the function |

Write the target as text directly in the decorator: the module, then the class if there is one, then the function.
The game reads it before the code runs. Several mods can change the same function.

Accept `*args, **kwargs`, as in the example. The mod then still works when the function gets a new argument.
Use `@replace` only when the others cannot do the work, because it hides every later change of the function.

### Helper functions

| Function | Use |
| --- | --- |
| `saved_data(game)` | A dictionary that the game saves for your mod. Put only JSON values in it |
| `add_button(screen, x, y, text, callback)` | Adds a button. Call it in `screen_built` |
| `show_message(title, text)` | Shows a window with text |

### When the code fails

The game turns off a mod that raises an error, shows its name, and continues. The terminal shows the full error.
If the game does not reach the main menu, the next start turns off the mods that were on.

## Restricted and Unrestricted

A mod with code starts as **Restricted**. The game then blocks its direct access to files, other programs, and the network.
A player can change it to **Unrestricted** on the Mods screen, and the mod can then do anything that the game can do.

Restricted stops mistakes and careless code. It does not stop a person who wants to do harm.
Use only code from people that you trust. A mod without code cannot run anything.

The browser version cannot restrict a mod.

## Saves

A save lists the mods that change the rules. The game warns you when you load it without one of them, and keeps that
mod's data in the save.

## Multiplayer

- In a real-time game, each player needs the same copies of the host's mods.
- In a tournament, the host must approve a move that a player made with other mods.
- Players can have different mods that change only text, images, or sounds.

A mod with code counts as a mod that changes the rules, unless its `mod.json` has `"cosmetic": true`.

A mod with code also makes AI turns slower on a computer with several processors, because the game then plans the orders
of AI countries in one process.
