"""Declare distributed sources and explicit platform differences.

This module must remain safe to import without game or packaging engines.
"""

from data.io.game_files import ASSETS_ROOT_DIR, DESKTOP_SOURCE_FILES, EXPORTS_DIR, NATIVE_BINARIES, SOURCE_FILES, SOURCE_PACKAGES, VIDEO_ENCODERS
from data.io.starting_defaults import STARTING_DEFAULTS_PATH

WINDOWS_DIST_DIR = "dist/windows"
WINDOWS7_DIST_DIR = "dist/windows7"
LINUX_DIST_DIR = "dist/linux"
MACOS_DIST_DIR = "dist/macos"
MACOS_BUILD_DIR = "build/macos"
WEB_DIST_DIR = "dist/web"
WEB_CONTENT_DIR = WEB_DIST_DIR + "/package"
WEB_SOURCE_FILES = SOURCE_FILES + ("libdragoman.so",)
# Standard library files that Pygbag omits and the game needs. The web build puts them beside main.py.
# Keep them out of the repository root, where they would replace desktop Python's own modules.
# Copy them from the Python version in ANDROID_RUNTIME_PYTHON, because they use its internal C modules.
WEB_STDLIB_DIR = "compilation_scripts/web_stdlib"
WEB_STDLIB_FILES = ("symtable.py",)
# Android runs the web distribution. Keep its native wrapper out of desktop/web archives.
ANDROID_PROJECT_DIR = "compilation_scripts/android"
ANDROID_PROJECT_FILES = (
    "settings.gradle", "build.gradle", "gradle.properties", "gradlew", "gradlew.bat",
    "gradle/wrapper/gradle-wrapper.jar", "gradle/wrapper/gradle-wrapper.properties",
    "app/build.gradle", "app/src/main/AndroidManifest.xml",
    "app/src/main/res/xml/network_security_config.xml",
    "app/src/main/java/org/greaterdiplomacy/gd5/MainActivity.java",
    "app/src/main/java/org/greaterdiplomacy/gd5/AndroidFiles.java",
    "app/src/main/java/org/greaterdiplomacy/gd5/AndroidHttp.java",
)
ANDROID_APPLICATION_ID = "org.greaterdiplomacy.gd5"


def android_apk():
    """Return the APK path, named after the game version like the other platforms' exports."""
    # data.constants loads game modules; importing it here keeps this module free of them.
    from data.constants import GAME_VERSION
    return f"dist/android/GD5 ANDROID {GAME_VERSION}.apk"


ANDROID_ICON = "icon/icon.png"
# Android loads the gzip game bundle. Pygbag's ZIP-format .apk is only for web hosting.
ANDROID_WEB_EXCLUDED_PATTERNS = ("*.apk",)
# Mirror the tested Pygbag runtime inside the APK. Verify cached downloads too:
# the public CDN can change independently of the installed build-time Pygbag.
ANDROID_RUNTIME_CDN = "https://pygame-web.github.io/cdn/"
ANDROID_RUNTIME_LOADER = "0.9.3/pythons.js"
ANDROID_RUNTIME_PYTHON = "python3.12"
ANDROID_RUNTIME_FILES = {
    ANDROID_RUNTIME_LOADER: "6da43e3e62c3db933421b99681e8ef99ed9b0ce1589ed8a0c69b88443278e019",
    "0.9.3/cpythonrc.py": "b8a0b8168b58ef7c38c17d4705c9cbe1751fa667a0a6d26ed26f0537134735de",
    "0.9.3/cpython312/main.js": "01c4e4dc7145a482ad259d8272ce73d97b58ec2a141bfb57e620347730d159c7",
    "0.9.3/cpython312/main.data": "b068df4d59b06b113cfc3c4d6419bdf699d2c2eeb547c9119e2044c98cdc4a59",
    "0.9.3/cpython312/main.wasm": "3cfb882de90feeb367325f0c58731932880c8f424fb5a670b98d035ae862b280",
    "0.9.3/empty.html": "b0693dc92f76e08bf1485b3dd9b514a2e31dfd6f39422a6b60edb722671dc98f",
    "index-0.9.3-cp312.json": "ec6edacc1b95700c99b8daecb8ce3949e58e96a1da5234c81d8a0071aa537213",
    "cp312/numpy-2.0.2-cp312-cp312-pyodide_2024_0_wasm32.whl": "ebfa5de0256e98fcd4ece4546e054dea50b73ecf735ec836237fd45bcc5eab1f",
    "cp312/pygame_ce-2.5.7-cp312-cp312-wasm32_bi_emscripten.whl": "4f2caa3020592950565f3649c41e2eeacd001be93da892d60e5a4a43d893a323",
    "vtx.js": "9c5f4de60a85dad9093862715094d67d9c8065872657ad3effa1a6cac6834797",
    "vt/xterm.js": "f0aea0f75f48559013ae6643c2479dd737d26da42d5524e6d2b70915ae6523c7",
    "vt/xterm.css": "832f3f2c603b43ad4351ff04970150cc7a873014276db126a6065c6dd81e4872",
    "vt/xterm-addon-image.js": "a4795cf0998c595de120f79a69c6e522db5fff28dba7c50c1e872ea81a89fd81",
}
# Standard library modules that the Pygbag runtime above omits. A top-level import of one stops the web and Android
# games at startup, but not the desktop game. Review this list when ANDROID_RUNTIME_FILES changes.
WEB_MISSING_STDLIB = frozenset((
    "aifc", "antigravity", "bdb", "cProfile", "cgi", "cgitb", "chunk", "cmd", "crypt", "dbm", "doctest", "ensurepip",
    "fcntl", "fileinput", "ftplib", "graphlib", "grp", "idlelib", "imaplib", "imghdr", "lib2to3", "mailbox", "mailcap",
    "modulefinder", "msilib", "msvcrt", "netrc", "nis", "nntplib", "nt", "nturl2path", "ossaudiodev", "pdb",
    "pickletools", "pipes", "poplib", "profile", "pstats", "pty", "pwd", "pyclbr", "pydoc_data", "resource",
    "rlcompleter", "sched", "shelve", "smtplib", "sndhdr", "socketserver", "spwd", "sre_compile", "sre_constants",
    "sre_parse", "statistics", "sunau", "symtable", "syslog", "tabnanny", "telnetlib", "termios", "this", "timeit",
    "tkinter", "tracemalloc", "turtle", "turtledemo", "uu", "venv", "wave", "winreg", "winsound", "wsgiref", "xdrlib",
    "xmlrpc", "zipapp",
))
DATA_DIRS = (ASSETS_ROOT_DIR, "base_maps", "scenarios")
EMPTY_DIRS = ("saves", "tournament_saves", "mods", EXPORTS_DIR)
WEB_EXCLUDED_SUBPACKAGES = ()
DEV_ONLY_PACKAGES = ("data.generators",)
DEV_ONLY_FILES = ("run_tests.py",)

# Keep each dynamic import explicit. Package discovery previously omitted screens
# from Windows archives even when discovery reported them.
HIDDEN_IMPORTS = (
    "screens.game.automation_screen",
    "screens.game.declare_independence",
    "screens.game.politics_screen",
    "screens.game.focus_tree",
    "screens.editors.focus_tree_editor",
    "screens.game.unit_events_screen",
    "screens.game.factories_screen",
    "screens.game.country_summary",
    "screens.game.battle_editor", "screens.game.battle_view",
    "screens.game.custom_battle",
    "screens.game.custom_battle_camera", "screens.game.custom_battle_editor",
    "screens.game.custom_battle_layout", "screens.game.custom_battle_render",
    "screens.game.custom_battle_roster", "screens.game.custom_battle_sprites",
    "screens.game.custom_battle_touch",
    "screens.game.tactical_retreat",
    "map_logic.custom_battle",
    "map_logic.tactical_campaign", "map_logic.tactical_land_ai", "map_logic.tactical_naval_ai",
    "map_logic.tactical_rules", "map_logic.tactical_units",
    "map_logic.battle_terrain",
    "map_logic.naval_battle",
    "map_logic.imports.save_output",
    "screens.game.tactical_orders",
    "screens.editors.unit_stats_editor",
    "map_logic.system32.unit_events",
    "map_logic.focus_trees",
    "map_logic.focus_rules", "map_logic.scenario_rules", "map_logic.scenario_options",
    "ui.dialogs.scenario_rule_editor",
    "ui.dialogs.province_picker",
    "map_logic.system32.air_processor", "map_logic.ai.ai_air_orders",
    "data.queries.supply",
    "map_logic.ai.ai_supply",
    "data.migrations",
    "data.migrations.validation",
    "data.migrations.released_content",
    "map_logic.diplomacy.diplomacy_lifecycle",
    "map_logic.actions.production_actions",
    "map_logic.actions.unit_actions", "map_logic.actions.player_actions",
    "map_logic.diplomacy.action_definitions", "map_logic.diplomacy.faction_records",
    "data.runtime_rules", "data.world_nations",
    "data.game_state", "data.session_state", "data.state_access",
    "data.research_display",
    "data.io.starting_defaults",
    "data.io.standalone_music",
    "ui.background_styles",
    "ui.music_playback",
    "ui.widgets.content_browser",
    "ui.widgets.pixel_art",
    "ui.navigation.touch_input",
    "ui.widgets.scroll_state",
)
RUNTIME_PACKAGES = (
    "screens", "screens.menus", "screens.setup", "screens.multiplayer",
    "screens.game", "screens.editors",
    "map_logic", "map_logic.actions", "map_logic.ai", "map_logic.diplomacy",
    "map_logic.imports", "map_logic.random_map", "map_logic.territory",
    "map_logic.system32",
    "ui", "ui.bars", "ui.camera", "ui.dialogs", "ui.information",
    "ui.navigation", "ui.panels", "ui.rendering", "ui.widgets",
    "data", "data.io", "data.map", "data.migrations", "data.queries", "data.multiplayer",
    "data.multiplayer.tournament", "data.multiplayer.realtime", "data.multiplayer.crossplay",
)
NATIVE_PACKAGES = ("dragoman", "cryptography", "quickjs", "py_mini_racer")
# py2app copies a third-party package's data files only when the package is listed.
# PyInstaller's own certifi hook already collects cacert.pem for desktop HTTPS requests.
MAC_DATA_PACKAGES = ("certifi",)
WINDOWS7_NATIVE_PACKAGES = ("quickjs",)
WINDOWS7_EXCLUDED_MODULES = ("dragoman", "cryptography", "py_mini_racer")
WINDOWS7_EXCLUDED_DISTRIBUTIONS = frozenset({"cryptography", "open-dragoman", "mini-racer"})
WINDOWS7_PATH_SHIM_URL = "https://github.com/nalexandru/api-ms-win-core-path-HACK/releases/download/0.3.1/api-ms-win-core-path-blender-0.3.1.zip"
WINDOWS7_PATH_SHIM_ZIP_SHA256 = "2cff5e3dc3b0a5e9241c1091230959cded50e3d2ff543308b68c6fba653a3bb6"
WINDOWS7_PATH_SHIM_ENTRY = "api-ms-win-core-path-blender/x64/api-ms-win-core-path-l1-1-0.dll"
WINDOWS7_PATH_SHIM_DLL_SHA256 = "a1f02f8f2b90f89d0bfae554d2ebd61d07c7454eabbc53236738143180e030ce"
MAC_INCLUDES = tuple(dict.fromkeys(("soloud", "pygame", "tkinter") + HIDDEN_IMPORTS))


def frozen_arguments(dist_dir, binary_separator, *, native_packages=NATIVE_PACKAGES,
                     excluded_modules=(), extra_binaries=()):
    """Return explicit PyInstaller arguments, preserving native dependencies.

    PyInstaller separates an --add-binary source from its destination with the
    host operating system's path separator, which is a semicolon on Windows and
    a colon everywhere else. Each caller passes the separator for the operating
    system that caller builds on, because neither PyInstaller build cross-compiles.
    """
    args = ["--clean", "--onefile", "--distpath", dist_dir]
    for package in native_packages:
        args.extend(("--collect-all", package))
    for module in excluded_modules:
        args.extend(("--exclude-module", module))
    for module in HIDDEN_IMPORTS:
        args.extend(("--hidden-import", module))
    for binary in NATIVE_BINARIES + tuple(extra_binaries):
        args.extend(("--add-binary", binary + binary_separator + "."))
    return args + ["main.py"]


def windows_arguments():
    """Return the PyInstaller arguments for the Windows build, which runs on Windows."""
    return frozen_arguments(WINDOWS_DIST_DIR, ";", extra_binaries=(VIDEO_ENCODERS["Windows"],))


def windows7_arguments(extra_binaries=()):
    """Return PyInstaller arguments for Windows 7, omitting Windows 8+ packages."""
    return frozen_arguments(
        WINDOWS7_DIST_DIR,
        ";",
        native_packages=WINDOWS7_NATIVE_PACKAGES,
        excluded_modules=WINDOWS7_EXCLUDED_MODULES,
        extra_binaries=extra_binaries,
    )


def linux_arguments():
    """Return the PyInstaller arguments for the Linux build, which runs on Linux."""
    return frozen_arguments(LINUX_DIST_DIR, ":", extra_binaries=(VIDEO_ENCODERS["Linux"],))
