"""Finds, checks, and loads mods.

A mod is a folder in mods/. The folder name is the mod's ID and the name that the player sees.

    mods/better_infantry/
        mod.json        author, description, and other details
        data/           optional JSON changes to the game's content (data/mod_changes.py applies them)
        assets/         optional art and sounds that replace the game's files with the same path
        code/           optional code. The game starts main.py, or main.js in a mod with the language "javascript"

A mod without code can run nothing on the player's computer.

mod.json keys, all optional:

    old_names    earlier folder names, which older saves can contain. rename_mod() writes them
    author, description          text for the Mods screen
    sandbox      "auto" follows the player's Restricted setting (default), "on" always restricts the mod,
                 and "off" asks the player to make it Unrestricted
    language     "python" starts code/main.py, which uses the modding module (default). "javascript" runs only code/main.js
                 (mod_javascript.py). The game never runs the files of the other language
    cosmetic     true when the mod's code changes only what one player sees or hears
    code_order   the order in which the Mod Maker lists the code files. It changes nothing in the game
    game_version and targets             written by Export, to find code that changed since then

How code loads:

1. install() runs before the game imports its own modules. It reads each mod's decorators, without running
   the mod, and finds the functions that they change.
2. When the game imports a module with such a function, _PreparedSourceLoader adds modding.shim to that function.
   Every caller then gets the changed function, including tables and `from x import y`.
3. run_code() runs each mod's code/main.py after the game's modules load.

JavaScript loads in another way: mod_changes.apply_rules runs code/main.js each time it sets the rules of the game. The
functions in mod_javascript.FUNCTIONS get modding.shim as in step 2, so that the code can change their results.

The game's own files are never changed, so turning off or deleting a mod restores the game at the next start.

Every mod with Python is either sandboxed or unsandboxed. JavaScript cannot reach the game or the computer, so it has no such setting.
The audit hook checks selected operations against registered module globals on the active Python call stack.
It also checks functions defined in a sandboxed mod when timers or threads call them.
A sandboxed mod that tries a blocked operation is turned off from the next launch on.
See documentation/other/SANDBOX_SECURITY.md for settings, import exceptions, and limitations.
The sandbox does not make untrusted code safe.

If the game does not reach the main menu with mods on, the next start turns those mods off.

Deliberately dependency-free (stdlib only, plus modding and mod_javascript) so it can run as the very first
thing main.py does, before anything else -- including data.constants -- has
loaded.
"""

import ast
import asyncio
import hashlib
import importlib
import importlib.abc
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import sys
import threading
import traceback
import warnings
from dataclasses import dataclass, field

import mod_javascript
import modding


def _base_dir():
    """The game folder mod targets are resolved against.

    In dev mode this is just the directory this file lives in. In a frozen
    build it must NOT be derived from __file__: PyInstaller only extracts
    __file__'s module to the temp _MEIPASS dir (gone once the process exits,
    and not where a user would drop a mods/ folder), and py2app zips this
    module into lib/pythonXY.zip, whose __file__ looks like
    ".../pythonXY.zip/mod_loader.pyc" -- os.path.dirname() of that names the
    zip archive itself, not a real directory, so every os.path.isdir(MODS_DIR)
    check below would silently and permanently fail.
    """
    if getattr(sys, "frozen", False):
        if hasattr(sys, "_MEIPASS"):
            # PyInstaller onefile: real, persistent files live next to the
            # executable, not in the temp dir __file__ would point to.
            return os.path.dirname(sys.executable)
        # py2app: sys.executable is Contents/MacOS/<name>; the bundle's real
        # (unzipped) resources -- and the loose .py source tree copied in
        # for mod target validation -- live in the sibling Contents/Resources.
        return os.path.normpath(os.path.join(os.path.dirname(sys.executable), "..", "Resources"))
    return os.path.dirname(os.path.abspath(__file__))


BASE_DIR = _base_dir()
MODS_DIR = os.path.join(BASE_DIR, "mods")
STATE_PATH = os.path.join(MODS_DIR, "enabled_mods.json")

MOD_FILE = "mod.json"
DATA_DIR, ASSETS_DIR, CODE_DIR = "data", "assets", "code"
CODE_START = "main"
SCRIPT_FILE = f"{CODE_START}.js"
#: {language of a mod's code: the name that the player sees}
LANGUAGES = {"python": "Python", "javascript": "JavaScript"}
#: {language: the file in the code folder that the game starts}
START_FILES = {"python": f"{CODE_START}.py", "javascript": SCRIPT_FILE}
SANDBOX_CHOICES = ("auto", "on", "off")
#: Data files that change no rules, so players in one multiplayer game can have different ones.
COSMETIC_DATA = {"text", "research_display"}
#: The packages whose functions a mod can change. main.py is separate, because it runs before the loader.
GAME_PACKAGES = ("data", "map_logic", "screens", "ui")
MAIN_MODULE = "main"
#: These run the mods, so no mod can change them.
RESERVED_MODULES = ("mod_loader", "modding", "mod_javascript")

#: No file or folder can have these characters or names on every system. data/queries/files.py uses them too. They are
#: here because this module runs before the game's own modules.
ILLEGAL_FILE_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_FILE_NAMES = re.compile(r"CON|PRN|AUX|NUL|(?:COM|LPT)[1-9]", re.IGNORECASE)

#: Exists while the game starts with mods on. Finding it at startup means that the last start failed.
START_MARKER = "starting.json"


@dataclass
class Mod:
    """One mod folder, as read from disk."""
    id: str
    path: str
    manifest: dict = field(default_factory=dict)
    data: dict = field(default_factory=dict)
    #: The files of a mod with the language Python
    code_files: list = field(default_factory=list)
    #: {path in the mod folder: bytes} of the code that the game runs. The files can change later, but the running code does not.
    code: dict = field(default_factory=dict, repr=False)
    #: The text of code/main.js in a mod with the language JavaScript, or None
    script: str = None
    #: The mod_javascript.Engine that runs the script. mod_changes.apply_rules makes it.
    engine: object = field(default=None, repr=False, compare=False)
    #: Changes when the code changes. It is the code that install() loaded, also when the files change later.
    code_hash: str = ""
    #: {name of a game asset, such as "images/Stack.png": the file that replaces it}
    assets: dict = field(default_factory=dict)
    #: The game functions that the code changes
    targets: list = field(default_factory=list)
    error: str = None
    #: Whether the Mod Maker can open this mod. read_mod reads the code last, so an error in the code still leaves the rest.
    editable: bool = False

    @property
    def name(self):
        """The name that the player sees. It is always the name of the folder."""
        return self.id

    @property
    def has_code(self):
        return bool(self.code_files) or self.script is not None

    @property
    def language(self):
        return self.manifest.get("language", "python")

    @property
    def sandbox_request(self):
        return self.manifest.get("sandbox", "auto")

    @property
    def cosmetic(self):
        """Whether players in one multiplayer game can have different copies of this mod. JavaScript changes only rules."""
        return (set(self.data) <= COSMETIC_DATA and self.script is None
                and (not self.code_files or bool(self.manifest.get("cosmetic"))))

    @property
    def gameplay_hash(self):
        """Differs between two copies of a mod that change the rules in different ways."""
        rules = {name: changes for name, changes in self.data.items() if name not in COSMETIC_DATA}
        return hashlib.sha256((json.dumps(rules, sort_keys=True) + self.code_hash).encode("utf-8")).hexdigest()[:16]


#: {mod ID: Mod} for the mods that install() loaded, in load order. Fixed until the game restarts, except that
#: reload_data() can change the mods without code.
_active_mods = {}
#: {mod ID: whether it runs sandboxed} for the active mods with Python.
_active_sandbox = {}
#: {mod ID: message} for mods whose code failed while it loaded.
_broken_mods = {}
#: {mod ID: asset stamps} of the mods that install() loaded. The game keeps the images and sounds that it started with.
_start_assets = {}
#: {ID that a mod had when its code loaded: its ID now} for mods that got a new name while they ran.
_renamed = {}


def active_mods():
    """The mods that are in effect now, in load order."""
    return list(_active_mods.values())


def gameplay_mods():
    """[{id, hash}] of the active mods that change the game for every player, in load order.

    Saves list them, and players in one multiplayer game need equal lists.
    """
    return [{"id": mod.id, "hash": mod.gameplay_hash} for mod in active_mods() if not mod.cosmetic]


def mod_names(mods):
    """Text that names the mods of a gameplay_mods list. The list can come from another player's file or computer."""
    if not isinstance(mods, list):
        return "unknown mods"
    names = [str(mod.get('id'))[:60] if isinstance(mod, dict) else "unknown mod" for mod in mods]
    return ", ".join(names[:10]) + (f", and {len(names) - 10} more" if len(names) > 10 else "") if names else "no mods"


def is_mod_active(mod_id):
    return mod_id in _active_mods


def is_mod_sandbox_active(mod_id):
    """Whether the running copy of a mod is sandboxed.

    A mod that is not running has nothing to differ from its setting, so this returns the setting.
    """
    return _active_sandbox.get(mod_id, is_mod_sandboxed(mod_id))


def mod_path(mod_id):
    return os.path.join(MODS_DIR, mod_id)


def asset_path(mod_id, name):
    """Where a mod keeps its replacement of a game asset such as "images/Stack.png"."""
    return os.path.join(mod_path(mod_id), ASSETS_DIR, *name.split("/"))


def mod_folders():
    """The ID of every mod in mods/, sorted for a predictable load order."""
    if not os.path.isdir(MODS_DIR):
        return []
    return sorted(name for name in os.listdir(MODS_DIR)
                  if not name.startswith(".") and os.path.isfile(os.path.join(MODS_DIR, name, MOD_FILE)))


# --- Settings ---------------------------------------------------------

def _load_state():
    if not os.path.isfile(STATE_PATH):
        return {}
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _save_state(state):
    os.makedirs(MODS_DIR, exist_ok=True)
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def _entry(mod_id):
    """The saved settings of one mod. A mod with no entry is off and sandboxed."""
    entry = _load_state().get(mod_id)
    return entry if isinstance(entry, dict) else {}


def is_mod_enabled(mod_id):
    return bool(_entry(mod_id).get("enabled", False))


def is_mod_sandboxed(mod_id):
    return bool(_entry(mod_id).get("sandboxed", True))


def _set_field(mod_id, key, value):
    state = _load_state()
    entry = state.get(mod_id)
    state[mod_id] = {**(entry if isinstance(entry, dict) else {}), key: value}
    _save_state(state)


def set_mod_enabled(mod_id, enabled):
    """Turn a mod on or off. None forgets every setting of the mod."""
    if enabled is not None:
        return _set_field(mod_id, "enabled", bool(enabled))
    state = _load_state()
    if state.pop(mod_id, None) is not None:
        _save_state(state)


def set_mod_sandboxed(mod_id, sandboxed):
    _set_field(mod_id, "sandboxed", bool(sandboxed))


# --- Reading a mod ----------------------------------------------------

def read_mod(path):
    """Read and check a mod folder without running its code. Mod.error says what is wrong with it."""
    mod = Mod(os.path.basename(path), path)
    try:
        mod.manifest = read_manifest(path)
        data_dir = os.path.join(path, DATA_DIR)
        if os.path.isdir(data_dir):
            for name in sorted(os.listdir(data_dir)):
                stem, extension = os.path.splitext(name)
                if extension.lower() == ".json":
                    mod.data[stem] = _read_json(os.path.join(data_dir, name), f"{DATA_DIR}/{name}")
        mod.assets = _asset_files(os.path.join(path, ASSETS_DIR))
        mod.editable = True
        _read_code(mod)
    except (OSError, UnicodeDecodeError, modding.ModError) as error:
        mod.error = str(error)
    return mod


def _read_code(mod):
    """Read the code in the mod's language. The other files in the code folder do nothing."""
    root = os.path.join(mod.path, CODE_DIR)
    files = {os.path.relpath(file, root).replace(os.sep, "/"): file
             for folder, _folders, names in os.walk(root) for file in (os.path.join(folder, name) for name in names)}
    problem = start_problem(mod.language, files)
    if problem:
        raise modding.ModError(problem)
    if START_FILES[mod.language] not in files:
        return
    if mod.language == "javascript":
        if sys.platform == "emscripten":
            raise modding.ModError("JavaScript mods work only in the desktop version of the game")
        mod.script = read_source(files[SCRIPT_FILE])
        _keep_code(mod, [files[SCRIPT_FILE]])
        return
    mod.code_files = sorted(file for name, file in files.items() if name.lower().endswith(".py"))
    _keep_code(mod, mod.code_files)
    _read_targets(mod)


def start_problem(language, names):
    """Why the code of a mod cannot start, or None. `names` are the files in its code folder. A mod without code has no problem."""
    start = START_FILES[language]
    if start in names or not any(name.lower().endswith((".py", ".js")) for name in names):
        return None
    return f"{CODE_DIR}/{start} is missing. A {LANGUAGES[language]} mod needs this file."


def _asset_files(directory):
    return {os.path.relpath(file, directory).replace(os.sep, "/"): file
            for folder, _folders, names in os.walk(directory) for file in (os.path.join(folder, name) for name in names)}


def _asset_stamps(assets):
    """{name: time of the last change} for a mod's assets."""
    return {name: os.path.getmtime(file) for name, file in assets.items()}


def _read_json(path, label):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except ValueError as error:
        raise modding.ModError(f"{label} is not valid JSON: {error}") from error
    if not isinstance(data, dict):
        raise modding.ModError(f"{label} must contain a JSON object")
    return data


def read_manifest(path):
    manifest = _read_json(os.path.join(path, MOD_FILE), MOD_FILE)
    for key in ("author", "description"):
        if not isinstance(manifest.get(key, ""), str):
            raise modding.ModError(f"{MOD_FILE}: {key} must be text")
    if manifest.get("sandbox", "auto") not in SANDBOX_CHOICES:
        raise modding.ModError(f"{MOD_FILE}: sandbox must be auto, on, or off")
    if manifest.get("language", "python") not in tuple(LANGUAGES):
        raise modding.ModError(f"{MOD_FILE}: language must be {' or '.join(LANGUAGES)}")
    if not isinstance(manifest.get("targets", {}), dict):
        raise modding.ModError(f"{MOD_FILE}: targets must be a JSON object")
    return manifest


def write_manifest(path, manifest):
    with open(os.path.join(path, MOD_FILE), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)


def is_reserved_file_name(name):
    return _RESERVED_FILE_NAMES.fullmatch(name.split(".", 1)[0]) is not None


def name_error(name, mod_id=None):
    """Why a mod cannot have this name, or None. `mod_id` is the mod that gets the name, if it exists.

    The folder gets the same name. Some systems ignore case in folder names, so two mods cannot differ only in case.
    """
    if not name.strip():
        return "Enter a name for the mod."
    if name != name.strip() or name.startswith(".") or name.endswith(".") or ILLEGAL_FILE_NAME_CHARS.search(name):
        return 'Mod Name cannot contain <>:"/\\|?*, control characters, or start or end with a period.'
    if is_reserved_file_name(name):
        return "Mod Name is reserved by the operating system. Choose another name."
    used = os.listdir(MODS_DIR) if os.path.isdir(MODS_DIR) else []
    if any(other != mod_id and other.casefold() == name.casefold() for other in used):
        return f"A mod named {name} already exists."
    return None


def create_mod(name, author=""):
    """Make an empty mod folder and return its ID, which is the name. ModError says why a name cannot be used."""
    error = name_error(name)
    if error:
        raise modding.ModError(error)
    os.makedirs(mod_path(name))
    write_manifest(mod_path(name), {"author": author, "description": ""})
    return name


def rename_mod(mod_id, name):
    """Give a mod's folder a new name. Check it with name_error first.

    The mod keeps its settings, its code continues to run, and older saves still find it through old_names.
    """
    manifest = read_manifest(mod_path(mod_id))
    os.rename(mod_path(mod_id), mod_path(name))
    manifest["old_names"] = list(dict.fromkeys([*(old for old in _old_names(manifest) if old != name), mod_id]))
    write_manifest(mod_path(name), manifest)
    state = _load_state()
    entry = state.pop(mod_id, None)
    # A deleted mod with this name can have left its settings.
    state.pop(name, None)
    _save_state(state if entry is None else {**state, name: entry})

    for registry in (_active_mods, _active_sandbox, _broken_mods, _start_assets):
        items = [(name if key == mod_id else key, value) for key, value in registry.items()]
        registry.clear()
        registry.update(items)
    running = _active_mods.get(name)
    if running is not None:
        running.id, running.path, running.manifest = name, mod_path(name), manifest
        running.assets = _asset_files(os.path.join(running.path, ASSETS_DIR))
    modding.rename_mod(mod_id, name)
    # A different mod can have started with the name that this mod has now.
    started_as = [old for old, current in _renamed.items() if current == mod_id]
    if not started_as and mod_id not in _renamed:
        started_as = [mod_id]
    _renamed.update(dict.fromkeys(started_as, name))


def _old_names(manifest):
    names = manifest.get("old_names")
    return [name for name in names if isinstance(name, str)] if isinstance(names, list) else []


def renamed_mods():
    """{old ID: ID now} of the active mods, for saves from before a mod got its name."""
    folders = mod_folders()
    return {old: mod.id for mod in active_mods() for old in _old_names(mod.manifest) if old not in folders}


def current_ids(saved_mods):
    """{ID in a save: ID now} of the active mods with another name than in the save. `saved_mods` is its gameplay_mods list.

    A mod got a new name, or an equal copy of it has another name, such as the copy that data/map/save_mods.py installs.
    """
    renamed = renamed_mods()
    for saved in saved_mods if isinstance(saved_mods, list) else ():
        if isinstance(saved, dict) and isinstance(saved.get("id"), str):
            equal = [mod["id"] for mod in gameplay_mods() if mod["hash"] == saved.get("hash")]
            if equal and saved["id"] not in equal:
                renamed[saved["id"]] = equal[0]
    return renamed


def with_current_ids(mod_data, saved_mods=()):
    """The data that mods keep in a game, under the IDs that the active mods have now. `saved_mods` is the save's gameplay_mods list."""
    renamed = current_ids(saved_mods)
    return {mod_id if renamed.get(mod_id, mod_id) in mod_data else renamed[mod_id]: data for mod_id, data in mod_data.items()}


def write_mod_copy(mod, path):
    """Copy a mod folder to a new path, with the rules and the code that the game uses now.

    The player can change the files of a mod while the game still runs the old ones.
    """
    shutil.copytree(mod.path, path, ignore=shutil.ignore_patterns("__pycache__"))
    if read_mod(path).gameplay_hash == mod.gameplay_hash:
        return
    write_manifest(path, mod.manifest)
    _write_data(path, mod.data)
    for name in read_mod(path).code:
        os.remove(os.path.join(path, *name.split("/")))
    for name, content in mod.code.items():
        file = os.path.join(path, *name.split("/"))
        os.makedirs(os.path.dirname(file), exist_ok=True)
        with open(file, "wb") as f:
            f.write(content)


def write_mod_data(mod_id, data):
    """Write the data files of a mod. A file with no changes is removed, so an export holds only changes."""
    _write_data(mod_path(mod_id), data)


def _write_data(path, data):
    folder = os.path.join(path, DATA_DIR)
    os.makedirs(folder, exist_ok=True)
    for name in os.listdir(folder):
        stem, extension = os.path.splitext(name)
        if extension.lower() == ".json" and not data.get(stem):
            os.remove(os.path.join(folder, name))
    for stem, changes in data.items():
        if changes:
            with open(os.path.join(folder, f"{stem}.json"), "w", encoding="utf-8") as f:
                json.dump(changes, f, indent=2, ensure_ascii=False)


STARTER_CODE = '''"""Code of this mod. The game runs it after you turn the mod on and restart the game."""

from modding import on


@on("game_started")
def hello(controller):
    print("Hello from my mod!")
'''


STARTER_SCRIPT = '''// Code of this mod. The game runs it after you turn the mod on and restart the game.

// This file shows every function of the game that JavaScript can change.
// "result" is the answer of the game, and your code returns the answer to use.
// Each example has a number that changes nothing: * 1, + 0, or - 0. Change it to use the example.
// Delete the examples that you do not use. Find Constant shows the rules that you can change too.

// The ID of the country in the examples. Edit Country shows the ID of each country.
const MY_COUNTRY = "Germany";

// ---- Economy ----

// The price of a building. result has manpower, materials, and fuel.
// building is a name such as "Fort Lvl 1". Here: the price of forts for one country.
after("get_building_cost", (result, building, country) => {
    if (country === MY_COUNTRY && building?.startsWith("Fort")) {
        result.materials *= 1;
    }
    return result;
});

// What a building produces. result has manpower, materials, and fuel.
// Here: the fuel from every factory.
after("get_building_output", (result, building) => {
    if (building?.includes("Factory")) {
        result.fuel *= 1;
    }
    return result;
});

// What a unit costs its country each turn. result has manpower, materials, and fuel.
// This unit has only name, health, attack, defense, and speed. Here: the fuel of fast units.
after("get_unit_upkeep", (result, unit, country) => {
    if (unit.speed > 1) {
        result.fuel *= 1;
    }
    return result;
});

// The price of making a province a core. result has manpower, materials, fuel, and turns.
// Here: the time that one country needs.
after("get_core_cost", (result, country) => {
    if (country === MY_COUNTRY) {
        result.turns *= 1;
    }
    return result;
});

// Research points for each slot. Here: the research of one country.
after("get_base_research_points", (result, country) => {
    return country === MY_COUNTRY ? result * 1 : result;
});

// ---- Combat ----

// In these functions, unit has type, country, health, max_health, attack, defense, and speed.
// type is a name such as "Medium Tank I".
// terrain is plains, forest, hills, mountain, desert, jungle, swamp, ocean, coastal_sea,
// inland_sea, or lakes.

// The number that multiplies a unit's damage on a terrain. Here: tanks in a forest.
after("terrain_damage_multiplier", (result, unit, terrain) => {
    return terrain === "forest" && unit.type?.includes("Tank") ? result * 1 : result;
});

// The damage that is left after a unit's defense. attack is the damage before it.
// Here: a unit blocks more damage as it loses health. The number is the extra damage that it
// blocks with almost no health left.
after("damage_after_defense", (result, unit, attack) => {
    const lost = unit.max_health ? 1 - unit.health / unit.max_health : 0;
    return result - 0 * lost;
});

// How many units can fight at the same time. Here: more units in a swamp or a jungle.
after("combat_width_for_terrain", (result, terrain) => {
    return ["swamp", "jungle"].includes(terrain) ? result + 0 : result;
});

// The defense that a fort gives to a unit. It is 0 without a fort.
// Here: forts on hills and mountains.
after("get_fort_defense_bonus", (result, unit, terrain) => {
    return ["hills", "mountain"].includes(terrain) ? result * 1 : result;
});

// How many provinces a unit can move in one turn. Here: units without damage.
after("unit_movement_speed", (result, unit) => {
    return result > 0 && unit.health === unit.max_health ? result + 0 : result;
});

// ---- AI countries ----

// How much an AI country wants a war with a target, from 0 to 1.
// Here: wars against one country.
after("war_desire", (result, country, target) => {
    return target === MY_COUNTRY ? result * 1 : result;
});

// How much an AI country wants peace with an enemy, from 0 to 1.
// Here: peace with one country.
after("peace_appetite", (result, country, enemy) => {
    return enemy === MY_COUNTRY ? result * 1 : result;
});
'''


def delete_code(mod_id):
    """Delete the mod's code folder and everything in it. Code that already runs stays until the game restarts."""
    path = os.path.join(mod_path(mod_id), CODE_DIR)
    if os.path.lexists(path):
        shutil.rmtree(path)


def _keep_code(mod, code_files):
    """Read the code files of a mod into Mod.code, and set its hash."""
    for file in code_files:
        with open(file, "rb") as f:
            mod.code[os.path.relpath(file, mod.path).replace(os.sep, "/")] = f.read()
    digest = hashlib.sha256()
    for name, content in sorted(mod.code.items()):
        digest.update(name.encode("utf-8"))
        # Another computer can store the same text with other line endings.
        digest.update(content.replace(b"\r\n", b"\n"))
    mod.code_hash = digest.hexdigest()


def _read_targets(mod):
    for path in mod.code_files:
        label = os.path.relpath(path, mod.path).replace("\\", "/")
        with open(path, "r", encoding="utf-8-sig") as f:
            source = f.read()
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError) as error:
            raise modding.ModError(f"{label}: {error}") from error
        for target in _written_targets(tree):
            if target not in mod.targets:
                check_target(target)
                mod.targets.append(target)


def _written_decorators(tree):
    """(name, text, line) of every decorator of the modding module, including `after("...")(function)`."""
    calls = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            calls += node.decorator_list
        elif isinstance(node, ast.Call):
            calls.append(node.func)
    for call in calls:
        if not isinstance(call, ast.Call) or not call.args:
            continue
        name = call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", None)
        target = call.args[0]
        if name in ("on", "before", "after", "wrap", "replace") and isinstance(target, ast.Constant) and isinstance(target.value, str):
            yield name, target.value, call.lineno


def _written_targets(tree):
    return (written for name, written, _line in _written_decorators(tree) if name != "on")


def code_problem(source):
    """(line, message) of the first mistake that stops this code from loading, or None. It does not run the code."""
    try:
        with warnings.catch_warnings():
            # A warning does not stop the code.
            warnings.simplefilter("ignore")
            tree = ast.parse(source)
            compile(tree, "<mod>", "exec", dont_inherit=True)
    except SyntaxError as error:
        return error.lineno or 1, error.msg
    except ValueError as error:
        return 1, str(error)
    for name, written, line in _written_decorators(tree):
        try:
            modding.check_event(written) if name == "on" else check_target(written)
        except modding.ModError as error:
            return line, str(error)
    return None


# --- Finding game functions -------------------------------------------

def module_file(module):
    """The source file of a game module, or None. Frozen builds keep the source next to the program."""
    parts = module.split(".")
    if parts[0] not in GAME_PACKAGES and module != MAIN_MODULE or not all(part.isidentifier() for part in parts):
        return None
    path = os.path.join(BASE_DIR, *parts)
    for candidate in (path + ".py", os.path.join(path, "__init__.py")):
        if os.path.isfile(candidate):
            return candidate
    return None


def functions(body, prefix=""):
    """(name, node) for every function and method that a module defines, but not functions inside functions."""
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield prefix + node.name, node
        elif isinstance(node, ast.ClassDef):
            yield from functions(node.body, f"{prefix}{node.name}.")
        elif isinstance(node, (ast.If, ast.Try)):
            yield from functions([*node.body, *node.orelse, *(child for handler in getattr(node, "handlers", ())
                                                               for child in handler.body)], prefix)


def read_source(path):
    with open(path, "r", encoding="utf-8-sig") as f:
        return f.read()


def split_target(target):
    """(module, function name) for a dotted target, or (None, None) when no part of it is a game module."""
    parts = target.split(".")
    for count in range(len(parts) - 1, 0, -1):
        module = ".".join(parts[:count])
        if module_file(module):
            return module, ".".join(parts[count:])
    return None, None


def check_target(target):
    """Raise ModError if mods cannot change this target."""
    if target.split(".")[0] in RESERVED_MODULES:
        raise modding.ModError(f"mods cannot change {target}")
    module, name = split_target(target)
    if not module or all(name != found for found, _node in functions(ast.parse(read_source(module_file(module))).body)):
        raise modding.ModError(f"cannot find {target}: this version of the game does not have it")


def game_files():
    """(module, path) of every file with functions that mods can change."""
    for package in GAME_PACKAGES:
        for folder, folders, names in os.walk(os.path.join(BASE_DIR, package)):
            folders[:] = sorted(entry for entry in folders if entry != "__pycache__")
            for file_name in sorted(names):
                if file_name.endswith(".py"):
                    path = os.path.join(folder, file_name)
                    module = os.path.relpath(path, BASE_DIR)[:-len(".py")].replace(os.sep, ".")
                    yield module.removesuffix(".__init__"), path


def target_fingerprints(targets):
    """{target: a short hash of the function's code}, ignoring blank lines, indentation, and comment lines."""
    result = {}
    for target in targets:
        module, name = split_target(target)
        source = read_source(module_file(module))
        lines = source.splitlines()
        code = [line.strip() for found, node in functions(ast.parse(source).body) if found == name
                for line in lines[node.lineno - 1:node.end_lineno]]
        text = "\n".join(line for line in code if line and not line.startswith("#"))
        result[target] = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return result


def changed_targets(mod):
    """The functions that this mod changes and that the game changed after the mod's export."""
    recorded = mod.manifest.get("targets", {})
    current = target_fingerprints([target for target in mod.targets if target in recorded])
    return [target for target, fingerprint in current.items() if fingerprint != recorded[target]]


def record_targets(mod_id, game_version):
    """Before an export, write which version of the game's functions the mod was made for."""
    mod = read_mod(mod_path(mod_id))
    if mod.error:
        return
    manifest = {**mod.manifest, "game_version": game_version}
    manifest.pop("targets", None)
    if mod.targets:
        manifest["targets"] = target_fingerprints(mod.targets)
    write_manifest(mod.path, manifest)


def waits_for_restart(mod):
    """What a restart changes for a mod that was just read: "on", "off", "changes", or None."""
    enabled, running = is_mod_enabled(mod.id), _active_mods.get(mod.id)
    if enabled != (running is not None):
        return "on" if enabled else "off"
    if running is not None:
        sandboxed = _effective_sandbox_setting(mod.id, mod.sandbox_request)
        if running.code_hash != mod.code_hash or mod.code_files and sandboxed != is_mod_sandbox_active(mod.id):
            return "changes"
    if _asset_stamps(mod.assets if enabled else {}) != _start_assets.get(mod.id, {}):
        return "changes"
    return None


def describe_mod(mod_id):
    """Everything that the Mods screen and the Mod Maker show about the state of one mod."""
    mod = read_mod(mod_path(mod_id))
    sandboxed = _effective_sandbox_setting(mod_id, mod.sandbox_request)
    error = mod.error or _broken_mods.get(mod_id)
    return {
        "name": mod.name,
        "author": mod.manifest.get("author", ""),
        "description": mod.manifest.get("description", ""),
        "enabled": is_mod_enabled(mod_id),
        "active": is_mod_active(mod_id),
        "valid": error is None,
        "editable": mod.editable,
        "error": error,
        "restart": None if error else waits_for_restart(mod),
        "data": {name: list(changes) for name, changes in mod.data.items() if changes},
        "assets": list(mod.assets),
        "has_code": mod.has_code,
        "has_python": bool(mod.code_files),
        "sandboxed": sandboxed,
        "sandbox_active": is_mod_sandbox_active(mod_id),
        "sandbox_request": mod.sandbox_request,
        "requests_unrestricted": bool(mod.code_files) and _requests_unrestricted(mod.sandbox_request, sandboxed),
        "changed_targets": [] if error else changed_targets(mod),
    }


def _effective_sandbox_setting(mod_id, declared_sandbox):
    """Combine the mod's own request with the player's setting.

    auto follows the player's setting. on always enables the sandbox.
    off permits unsandboxed execution only when the player also selects it,
    so a conflicting off request keeps the sandbox enabled.
    install() and the Mods screen (through describe_mod) both use this result.
    """
    if declared_sandbox == "on":
        return True
    return is_mod_sandboxed(mod_id)


def _requests_unrestricted(declared_sandbox, sandboxed):
    """Whether a mod asks to be Unrestricted but runs Restricted by the player's setting."""
    return declared_sandbox == "off" and sandboxed


# --- Sandboxing -------------------------------------------------------
#
# The audit hook checks selected operations against all active Python frames.
# Registration uses each mod's module dictionary identity, not a removable sentinel.
# Captured event tables resist reassignment of their module attributes.
# Synchronous calls through game functions still retain the mod's frame.
#
# A callback defined in a registered mod retains its registered globals.
# Deferred work with unregistered globals can run without a mod frame.
# Scheduling origins are not recorded. Browser calls can also bypass audit events.
# See documentation/other/SANDBOX_SECURITY.md for the full rules and limitations.

_SANDBOX_BLOCKED_EVENTS = frozenset({
    "open", "os.remove", "os.rmdir", "os.removedirs", "os.rename", "os.replace",
    "os.mkdir", "os.makedirs", "os.truncate", "os.chmod", "os.chown", "os.chflags",
    "os.lchflags", "os.link", "os.symlink", "os.listdir", "os.scandir", "os.system",
    "os.popen", "os.spawn", "os.exec", "os.fork", "os.forkpty", "os.posix_spawn",
    "os.kill", "os.killpg", "os.putenv", "os.unsetenv", "os.startfile",
    "subprocess.Popen", "shutil.rmtree", "shutil.copyfile", "shutil.copytree",
    "shutil.move", "pygame.image.save",
})
# SQLite and the Windows functions in _winapi open files and start programs themselves, so Python reports
# no "open" or "subprocess.Popen" event for them.
_SANDBOX_BLOCKED_PREFIXES = ("socket.", "ctypes.", "sqlite3.", "_winapi.")

# Module-name prefixes for CPython's own import machinery. When the *direct*
# caller of a blocked event is one of these, the hook skips the stack walk
# entirely: the import system legitimately opens .py files and lists
# directories to load modules a sandboxed mod asked for, and blocking that
# breaks every `import` statement a sandboxed mod issues. The threat model
# is the mod's *own* code doing I/O, not the import system's bookkeeping.
#
# Walking the stack underneath import machinery would still catch the mod's
# frame (which is what we want for game functions called by the mod, where
# the direct caller is the game function -- NOT import machinery). So this
# carve-out only applies when importlib itself is the immediate caller.
_IMPORT_MACHINERY_PREFIXES = (
    "_frozen_importlib",
    "_frozen_importlib_external",
    "importlib",
)

_audit_hook_installed = False
# Filled in by _install_sandbox_audit_hook(). _ModCodeLoader.exec_module
# uses it to register each sandboxed mod's module __dict__ id. Storing the
# *registrar* (rather than the set itself) as a module attribute is fine:
# the set is captured in the registrar's closure and is not reachable by
# reassigning this name. A sandboxed mod that reassigns
# _register_sandboxed_module = lambda *args: None only breaks *future*
# registrations -- its own module was already registered before its
# top-level code started running.
_register_sandboxed_module = None


# Web only: active while the loader writes enabled_mods.json on the blocked
# mod's own thread, so the hook does not block that write. Desktop never
# sets it (see turn_off).
_state_write = threading.local()


def _write_turned_off(mod_id):
    try:
        set_mod_enabled(mod_id, False)
    except OSError as e:
        print(f"[WARN] Could not turn off mod '{mod_id}': {e}")
        return
    # pygbag's filesystem is in memory, so the change must also reach IndexedDB.
    # Use only loaded modules: importing here could wait on an import lock the blocked thread holds.
    platform_module, constants = sys.modules.get("data.platform"), sys.modules.get("data.constants")
    if sys.platform == "emscripten" and platform_module and constants:
        platform_module.sync_persisted_dir(constants.MODS_DIR)
    print(f"Turned off mod '{mod_id}'.")


def _install_sandbox_audit_hook():
    """Install the PEP 578 audit hook with registration data and event tables in a closure.

    Reassigning module attributes does not replace these captured values.
    """
    global _audit_hook_installed, _register_sandboxed_module
    if _audit_hook_installed:
        return

    # Snapshot at install time. Even if a mod reassigns the module-level
    # _SANDBOX_BLOCKED_EVENTS later (e.g. via `import mod_loader;
    # mod_loader._SANDBOX_BLOCKED_EVENTS = set()`), the hook keeps using
    # these captured copies.
    blocked_events = frozenset(_SANDBOX_BLOCKED_EVENTS)
    blocked_prefixes = tuple(_SANDBOX_BLOCKED_PREFIXES)
    import_prefixes = tuple(_IMPORT_MACHINERY_PREFIXES)

    # id(module.__dict__) -> mod ID for every sandboxed module
    # registered this process. We hold strong refs to the modules themselves
    # so their __dict__ isn't GC'd before the module is (which would let a
    # future dict get the same id() and falsely read as sandboxed).
    sandboxed_dict_ids = {}
    sandboxed_module_refs = []
    # Mods this process already turned off, so a mod that retries every frame
    # does not rewrite enabled_mods.json every frame.
    turned_off = set()
    # A mod can reach _state_write, so the hook reads it only on web, where the sandbox protects nothing.
    state_write = _state_write if sys.platform == "emscripten" else None
    start_thread = threading.Thread

    def register(module, mod_id):
        sandboxed_dict_ids[id(module.__dict__)] = mod_id
        sandboxed_module_refs.append(module)

    def turn_off(mod_id):
        """Disable a mod that tried a blocked operation, from the next launch on.

        A Restricted mod that changes the Mods screen can make it fail every
        time it opens. The player could then not turn the mod off without
        editing enabled_mods.json by hand.
        """
        if mod_id in turned_off:
            return
        turned_off.add(mod_id)
        mod_id = _renamed.get(mod_id, mod_id)
        if sys.platform == "emscripten":
            # pygbag has no threads. Relaxing the hook for this write is
            # acceptable only because the sandbox protects nothing on web.
            state_write.active = True
            try:
                _write_turned_off(mod_id)
            finally:
                state_write.active = False
            return
        # Never relax the hook on desktop: the write calls module functions a mod
        # can replace, and its replacement would then run unchecked. A new thread
        # has no mod frame on its stack, so the ordinary rules permit the write.
        writer = start_thread(target=_write_turned_off, args=(mod_id,), name="gd5-mod-turn-off")
        writer.start()
        writer.join(timeout=5)

    def is_import_machinery(frame):
        if frame is None:
            return False
        name = frame.f_globals.get("__name__", "")
        if not name:
            return False
        for p in import_prefixes:
            if name == p or name.startswith(p + "."):
                return True
        return False

    def hook(event, args):
        if event not in blocked_events and not any(
            event.startswith(p) for p in blocked_prefixes
        ):
            return
        if state_write is not None and getattr(state_write, "active", False):
            return
        # frame 0 is this hook itself; frame 1 is whatever Python code directly
        # invoked the audited operation.
        try:
            frame = sys._getframe(1)
        except (ValueError, RuntimeError):
            # No Python frame at all (e.g. the event fired from a C-level
            # call site with no Python caller). Be conservative: if we can't
            # tell who called it, allow it. The common case is interpreter
            # startup, not a mod smuggling an op through C.
            return

        # If the *direct* caller is Python's import machinery, skip the
        # stack walk entirely. The import system legitimately opens .py
        # files (read), lists directories, etc. to load modules a sandboxed
        # mod asked for via `import`. Blocking that breaks every import a
        # sandboxed mod issues, which makes the sandbox unusable rather than
        # safer.
        #
        # The threat model the sandbox is closing is "the mod's own code
        # does I/O via a game function it called" -- in that case the
        # direct caller is the game function, NOT importlib, so the
        # carve-out doesn't apply and the stack walk still catches the
        # mod's frame underneath.
        if is_import_machinery(frame):
            return

        # Walk the FULL call stack. If ANY frame on the stack has its
        # f_globals registered as a sandboxed mod's module __dict__, block.
        # This closes:
        #
        #   - the "delete your own marker" bypass (no marker in __dict__
        #     anymore; sandboxed-ness is keyed by dict identity);
        #   - the "hop through a game function that does file I/O" bypass
        #     (the mod's frame is still on the stack underneath the game
        #     function's);
        #   - the "exec(open, fresh_globals)" bypass (same -- the mod's
        #     frame is f_back of the exec'd frame).
        #
        # Mod-defined callbacks retain their registered globals, including on timers.
        # Deferred code with unregistered globals can lack a sandboxed frame.
        # See documentation/other/SANDBOX_SECURITY.md.
        # The blocked mod is turned off so it cannot block the same screen on the next launch.
        while frame is not None:
            mod_id = sandboxed_dict_ids.get(id(frame.f_globals))
            if mod_id is not None:
                turn_off(mod_id)
                raise modding.ModBlocked(
                    f"'{event}' is blocked because the Restricted mod '{_renamed.get(mod_id, mod_id)}' "
                    "tried to use it, so the game turned the mod off. Restart the game "
                    "to play without it. If you trust the mod and it needs this access, "
                    "turn it on again and set it to Unrestricted on the Mods screen."
                )
            frame = frame.f_back

    sys.addaudithook(hook)
    _register_sandboxed_module = register
    _audit_hook_installed = True


# --- Loading ----------------------------------------------------------

def _report_image_saves():
    """Make pygame report an event when it saves an image to a path, so that the sandbox can block it.

    pygame opens the file in C, so Python reports nothing. A mod that finds the original function can still use it.
    """
    audit = sys.audit

    def reporting(original):
        def save(surface, file, *args, **kwargs):
            # A file object needs no event, because opening it reported one.
            if isinstance(file, (str, bytes, os.PathLike)):
                audit("pygame.image.save", file)
            return original(surface, file, *args, **kwargs)
        return save

    for module in (sys.modules.get("pygame.image"), sys.modules.get("pygame.imageext")):
        for name in ("save", "save_extended"):
            if hasattr(module, name):
                setattr(module, name, reporting(getattr(module, name)))


class _PreparedSourceLoader(importlib.machinery.SourceFileLoader):
    """Load a game module from its own source, with modding.shim on the functions that mods change."""

    def __init__(self, module, path, names):
        super().__init__(module, path)
        self.names = names

    def get_code(self, fullname):
        # get_data runs inside Python's import system, which the sandbox allows.
        tree = ast.parse(self.get_data(self.path))
        for name, node in functions(tree.body):
            if name in self.names:
                # Last in the list, so it is closest to the function. property, classmethod, and caches then work.
                shim = ast.parse(f"__gd5_shim__({f'{fullname}.{name}'!r})", mode="eval").body
                for part in ast.walk(shim):
                    ast.copy_location(part, node)
                node.decorator_list.append(shim)
        return compile(tree, self.path, "exec")

    def exec_module(self, module):
        module.__gd5_shim__ = modding.shim
        super().exec_module(module)


class _ModCodeLoader(importlib.machinery.SourceFileLoader):
    """Load one file of a mod's code. A sandboxed mod's file is registered before it runs."""

    def __init__(self, module, path, mod_id):
        super().__init__(module, path)
        self.mod_id = mod_id

    def get_code(self, fullname):
        # Compile each time. A cached __pycache__ folder would end up in the mod's export.
        return compile(self.get_data(self.path), self.path, "exec")

    def exec_module(self, module):
        # Registering is a closure of the audit hook, so the mod cannot undo it.
        if _active_sandbox.get(self.mod_id) and _register_sandboxed_module is not None:
            _register_sandboxed_module(module, self.mod_id)
        super().exec_module(module)


class _ModFinder(importlib.abc.MetaPathFinder):
    def __init__(self):
        #: {game module: names of the functions that mods change}
        self.prepared = {}

    def find_spec(self, fullname, path, target=None):
        if fullname in self.prepared and fullname != MAIN_MODULE:
            file = module_file(fullname)
            loader = _PreparedSourceLoader(fullname, file, self.prepared[fullname])
        elif fullname == modding.MOD_PACKAGE:
            # The parent of every mod's package. It has no file.
            spec = importlib.machinery.ModuleSpec(fullname, None, is_package=True)
            spec.submodule_search_locations = []
            return spec
        elif fullname.startswith(modding.MOD_PACKAGE + "."):
            package, *rest = fullname.split(".")[1:]
            mod = _active_mods.get(modding.mod_ids.get(f"{modding.MOD_PACKAGE}.{package}"))
            if mod is None:
                return None
            file = os.path.join(mod.path, CODE_DIR, *rest)
            if os.path.isfile(file + ".py") and rest:
                file += ".py"
            elif os.path.isfile(os.path.join(file, "__init__.py")):
                file = os.path.join(file, "__init__.py")
            elif os.path.isdir(file):
                # A folder without __init__.py, including the code folder itself.
                spec = importlib.machinery.ModuleSpec(fullname, None, is_package=True)
                spec.submodule_search_locations = [file]
                return spec
            else:
                return None
            loader = _ModCodeLoader(fullname, file, mod.id)
        else:
            return None
        locations = [os.path.dirname(file)] if os.path.basename(file) == "__init__.py" else None
        return importlib.util.spec_from_file_location(fullname, file, loader=loader, submodule_search_locations=locations)


_finder = _ModFinder()


def _package_name(mod_id):
    """The module name of a mod's code folder. A dot would split it into two modules."""
    return f"{modding.MOD_PACKAGE}.{mod_id.replace('.', '_')}"


def install():
    """Load every mod that is on, and prepare the functions that their code changes.

    Safe to call with a damaged settings file or a broken mod: the game starts without that mod.

    On web, restore_mods_dir_from_indexeddb() must already have been awaited
    before this runs, or mods/ will still be empty in pygbag's in-memory
    filesystem -- see that function's docstring and main.py's _bootstrap().
    """
    try:
        _recover_from_failed_start()
        activate([mod_id for mod_id in mod_folders() if is_mod_enabled(mod_id)])
        _start_assets.update((mod.id, _asset_stamps(mod.assets)) for mod in active_mods() if mod.assets)
        if _active_mods:
            _write_start_marker(list(_active_mods))
    except Exception as e:
        # Mod boundary: mod files can cause any error; the game continues without mods.
        print(f"[ERROR] Mod loading failed, continuing without mods: {e}")
        traceback.print_exc()


def activate(mod_ids):
    """Load the named mods."""
    for mod_id in mod_ids:
        mod = read_mod(mod_path(mod_id))
        if mod.error:
            print(f"[WARN] Skipping mod '{mod_id}': {mod.error}")
            continue
        _active_mods[mod_id] = mod
        if mod.script is not None:
            for name, function in mod_javascript.FUNCTIONS.items():
                _prepare_target(function.target)
                modding.add_change(mod_id, "after", function.target, mod_javascript.result_change(mod, name))
        if not mod.code_files:
            continue
        _active_sandbox[mod_id] = _effective_sandbox_setting(mod_id, mod.sandbox_request)
        modding.mod_ids[_package_name(mod_id)] = mod_id
        for target in mod.targets:
            _prepare_target(target)
        if _active_sandbox[mod_id] and sys.platform == "emscripten":
            print(f"Mod '{mod_id}' is set to Restricted, but on the web build the "
                  "Python-level sandbox does not extend to platform.window or browser "
                  "APIs. Treat it as fully privileged.")
    if any(_active_sandbox.values()):
        _install_sandbox_audit_hook()
    if (_active_sandbox or _finder.prepared) and _finder not in sys.meta_path:
        sys.meta_path.insert(0, _finder)


def _prepare_target(target):
    modding.prepare(target)
    module, name = split_target(target)
    _finder.prepared.setdefault(module, set()).add(name)


def use_data_mods(mods):
    """Make exactly these mods active. An AI order worker calls this with the game's mods, which have no code."""
    _active_mods.clear()
    _active_mods.update((mod.id, mod) for mod in mods)


def reload_data():
    """Read the mods' data again, after the player changed or toggled one. Returns the active mods.

    A mod with code keeps running or stays off until the game restarts, but its data changes at once.
    """
    with_code = {mod_id: mod for mod_id, mod in _active_mods.items() if mod.has_code}
    _active_mods.clear()
    for mod_id in dict.fromkeys([*mod_folders(), *with_code]):
        mod = read_mod(mod_path(mod_id))
        if mod_id in with_code:
            _active_mods[mod_id] = with_code[mod_id]
            if not mod.error:
                with_code[mod_id].data, with_code[mod_id].assets = mod.data, mod.assets
            continue
        if is_mod_enabled(mod_id) and not mod.error and not mod.has_code:
            _active_mods[mod_id] = mod
    return active_mods()


def run_code(main_module):
    """Run each active mod's code. main.py calls this after it imports the game's modules.

    main_module is main.py itself. The import system cannot prepare its functions, because it is already running.
    """
    _prepare_main(main_module)
    if _audit_hook_installed:
        _report_image_saves()
    for mod_id in [mod_id for mod_id in _active_mods if mod_id in _active_sandbox]:
        try:
            importlib.import_module(f"{_package_name(mod_id)}.{CODE_START}")
        except (Exception, SystemExit) as error:
            # Mod boundary: mod code can raise anything; the game continues without that mod.
            leave_out(mod_id, error)


def leave_out(mod_id, error):
    """Continue without a mod whose code failed while it loaded. The Mods screen shows the error."""
    _broken_mods[mod_id] = f"failed to load: {type(error).__name__}: {error}"
    modding.forget(mod_id)
    _active_mods.pop(mod_id)
    _active_sandbox.pop(mod_id, None)
    print(f"[WARN] Mod '{mod_id}' failed to load, so the game continues without it.")
    _run_outside_mods(lambda: traceback.print_exception(error))


def _prepare_main(main_module):
    for name in _finder.prepared.get(MAIN_MODULE, ()):
        *classes, function = name.split(".")
        owner = main_module
        for class_name in classes:
            owner = getattr(owner, class_name)
        setattr(owner, function, modding.shim(f"{MAIN_MODULE}.{name}")(vars(owner)[function]))


def _run_outside_mods(task):
    """Run the loader's own file work so that the sandbox does not take it for a mod's.

    Never relax the hook on desktop: the task calls module functions a mod can replace, and its replacement
    would then run unchecked. A new thread has no mod frame on its stack, so the ordinary rules permit the task.
    pygbag has no threads, and the sandbox protects nothing on web.
    """
    if sys.platform == "emscripten":
        return task()
    thread = _start_thread(target=task, name="gd5-mod-report")
    thread.start()
    thread.join(timeout=5)


_start_thread = threading.Thread


def _stop_failed_mod(mod_id, error):
    """modding.fail calls this when a running mod raised an error."""
    def report():
        traceback.print_exception(error)
        _write_turned_off(mod_id)
    if sys.platform == "emscripten":
        _state_write.active = True
        try:
            report()
        finally:
            _state_write.active = False
    else:
        _run_outside_mods(report)


modding.stop_mod = _stop_failed_mod


# --- Failed starts ----------------------------------------------------

def _start_marker_path():
    return os.path.join(MODS_DIR, START_MARKER)


def _write_start_marker(mod_ids):
    text = json.dumps(mod_ids)
    if sys.platform == "emscripten":
        # Files reach IndexedDB too late for a start that fails. localStorage writes at once.
        import platform
        platform.window.localStorage.setItem("gd5_mods_starting", text)
        return
    with open(_start_marker_path(), "w", encoding="utf-8") as f:
        f.write(text)


def _read_start_marker():
    if sys.platform == "emscripten":
        import platform
        text = platform.window.localStorage.getItem("gd5_mods_starting")
        return json.loads(str(text)) if text else []
    if not os.path.isfile(_start_marker_path()):
        return []
    with open(_start_marker_path(), "r", encoding="utf-8") as f:
        return json.load(f)


def start_finished():
    """The game reached its first frame, so the active mods did not stop it from starting."""
    if sys.platform == "emscripten":
        import platform
        platform.window.localStorage.removeItem("gd5_mods_starting")
    elif os.path.isfile(_start_marker_path()):
        os.remove(_start_marker_path())


def _recover_from_failed_start():
    try:
        mod_ids = _read_start_marker()
    except ValueError:
        # The computer stopped while the game wrote the marker.
        mod_ids = mod_folders()
    turned_off = [mod_id for mod_id in mod_ids if is_mod_enabled(mod_id)]
    for mod_id in turned_off:
        set_mod_enabled(mod_id, False)
    start_finished()
    if turned_off:
        modding.notices.append("The game did not finish starting last time, so it turned off your mods:\n\n"
                               + "\n".join(turned_off) + "\n\nTurn them on again one at a time to find the cause.")


async def restore_mods_dir_from_indexeddb():
    """Web only, and must be *awaited* from a coroutine main.py's own
    asyncio.run(_bootstrap()) is actually driving -- see main.py's
    _bootstrap()/_import_project_modules(), which call this before
    install() and before any other project module import. Calling this via
    a second, separate asyncio.run() (as an earlier version of this function
    did) does NOT work: pygbag's own aio.run() (see
    pygbag/support/cross/aio/__init__.py's run()) already calls itself once
    internally before main.py ever starts executing, so every call after
    that first one just logs "aio.run called twice" and returns immediately
    without pumping anything -- the given coroutine gets queued onto pygbag's
    requestAnimationFrame-driven task loop and only actually runs frames
    later, long after whatever synchronous code called asyncio.run() has
    already moved on. Confirmed by reading that file directly, and by the
    browser console: the [gd5 mods] logs below printed in the wrong order
    around install()'s own logging when this was called that way. A bare
    `await` from within a coroutine that loop is already stepping (i.e.
    _bootstrap()) doesn't have this problem.

    pygbag 0.9.3's WASM build only links MEMFS in (see the matching comment
    in data/platform.py), so the virtual filesystem starts completely empty
    on every page load/refresh -- a mod uploaded (and mirrored into
    IndexedDB via data.platform.sync_persisted_dir) in an earlier session
    would otherwise just be invisible to install() on the very next refresh,
    even though the mirror is still sitting in IndexedDB. That mirror can
    only be read back asynchronously (no synchronous browser API for
    IndexedDB exists), and install() has to run before any other project
    module is imported (see this file's own docstring), so this can't just
    delegate to data.platform.restore_persisted_dir() -- importing
    data.platform this early would let it dodge a mod that changes a
    function there.
    So this duplicates just the read half of data/platform.py's
    hand-rolled IndexedDB glue, kept self-contained and stdlib-only like
    the rest of this file.
    """
    if sys.platform != "emscripten":
        return
    import platform  # stdlib `platform`, patched by pygbag with `.window` on web

    # print() apparently doesn't reach the browser devtools console under
    # pygbag (only its own in-page terminal overlay does) -- these diagnostics
    # matter enough, for code this hard to test outside a real browser, to go
    # straight to window.console.log via JS instead, so a player can actually
    # see and report them. Every call is wrapped so a logging failure itself
    # can never be why mod restore breaks.
    def _log(msg):
        try:
            platform.window.console.log(str(msg))
        except Exception:
            # Browser console logging is optional.
            pass

    target = os.path.abspath(MODS_DIR)
    _log(f"[gd5 mods] restoring {target!r} from IndexedDB...")

    platform.window.eval(
        "window.__gd5_mods_pull = function(root) {"
        "  window.__gd5_mods_pull_ready = false;"
        "  window.__gd5_mods_pull_error = null;"
        "  var req = indexedDB.open('gd5_persist', 1);"
        "  req.onupgradeneeded = function(e) {"
        "    var db = e.target.result;"
        "    if (!db.objectStoreNames.contains('files')) db.createObjectStore('files');"
        "  };"
        "  req.onsuccess = function(e) {"
        "    var db = e.target.result;"
        "    var tx = db.transaction('files', 'readonly');"
        "    var store = tx.objectStore('files');"
        "    var prefix = root + '/';"
        "    var n = 0;"
        "    var cur = store.openCursor();"
        "    cur.onsuccess = function(ev) {"
        "      var cursor = ev.target.result;"
        "      if (cursor) {"
        "        var path = cursor.key;"
        "        if (path.indexOf(prefix) === 0) {"
        "          var dir = path.substring(0, path.lastIndexOf('/'));"
        "          try { FS.mkdirTree(dir); } catch (e) {}"
        "          try { FS.writeFile(path, new Uint8Array(cursor.value)); n++; }"
        "          catch (e) { window.__gd5_mods_pull_error = 'writeFile ' + path + ': ' + e; }"
        "        }"
        "        cursor.continue();"
        "      } else {"
        "        console.log('[gd5 mods] IndexedDB cursor done, ' + n + ' file(s) restored under ' + prefix);"
        "      }"
        "    };"
        "    tx.oncomplete = function() { window.__gd5_mods_pull_ready = true; };"
        "    tx.onerror = function() { window.__gd5_mods_pull_error = String(tx.error); window.__gd5_mods_pull_ready = true; };"
        "  };"
        "  req.onerror = function() { window.__gd5_mods_pull_error = String(req.error); window.__gd5_mods_pull_ready = true; };"
        "};"
    )
    platform.window.__gd5_mods_pull(target)
    for i in range(200):  # ~20s safety net, mirrors data/platform.py's own polling loops
        if platform.window.__gd5_mods_pull_ready:
            err = platform.window.__gd5_mods_pull_error
            _log(f"[gd5 mods] pull finished after {i * 0.1:.1f}s"
                 + (f" with error: {err}" if err else ""))
            break
        await asyncio.sleep(0.1)
    else:
        _log("[gd5 mods] pull timed out after 20s")

    _log(f"[gd5 mods] mods/ dir now contains: {mod_folders()}")
