"""Cross-play with Open Doctrines, through the optional libmygrant library.

Mygrant adds no rule to either game; it translates between their network
protocols. This module is the whole of what GD5 needs to know about it:
whether the library is installed, the three remembered choices, the one-time
data preparation, and one bridge session that hands GD5 a normal real-time
invite. The invite is joined by the existing Realtime_Join screen, so a
cross-play match is an ordinary GD5 real-time match from there on.

Nothing here touches pygame, so a test can drive it with no display.

The library is optional. Without it available() is False and no screen offers
the feature; GD5 behaves exactly as before.
"""

import json
import os
import sys
import threading

import data.constants as c
from data.platform import IS_WEB

# Phases the screen shows, in the order a player meets them.
IDLE = "idle"
PREPARING = "preparing"
STARTING = "starting"
FAILED = "failed"
STOPPED = "stopped"

_FOLDER_NAME = ".gd5_crossplay"
_SETTINGS_NAME = ".gd5_crossplay.json"
_MARKER_NAME = "prepared.json"
# Where an Open Doctrines install keeps its shipped maps, per layout.
_OD_LAYOUTS = ("", os.path.join("OpenDoctrines.app", "Contents"), "Contents")
_binding = None
_binding_error = ""


def game_root():
    """GD5's own folder: data/multiplayer/crossplay/manager.py, four levels up."""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


def _game_folder_library():
    """A libmygrant beside the game (the binding itself looks in $MYGRANT_LIB and
    its own folder), or None to let the binding search."""
    if os.environ.get("MYGRANT_LIB"):
        return None
    names = {"darwin": ["libmygrant.dylib"], "win32": ["mygrant.dll", "libmygrant.dll"]}.get(sys.platform, ["libmygrant.so"])
    root = game_root()
    for folder in (root, os.path.join(root, "lib")):
        for name in names:
            path = os.path.join(folder, name)
            if os.path.exists(path):
                return path
    return None


def binding():
    """The mygrant binding, or None when the library cannot be loaded."""
    global _binding, _binding_error
    if _binding is not None or _binding_error or IS_WEB:
        return _binding
    try:
        # Optional native library: any failure to load it means "not installed", never a broken game.
        from data.multiplayer.crossplay import mygrant_binding
        mygrant_binding.load(_game_folder_library())
    except (ImportError, OSError, RuntimeError) as exc:
        _binding_error = str(exc)
        return None
    _binding = mygrant_binding
    return _binding


def available():
    return binding() is not None


def unavailable_reason():
    binding()
    return _binding_error or ("Cross-play is not available in the browser build." if IS_WEB else "")


def od_install_root(directory):
    """The folder holding data/STDmaps/map.odmap for this Open Doctrines folder, or ""."""
    if not directory:
        return ""
    for layout in _OD_LAYOUTS:
        root = os.path.join(directory, layout) if layout else directory
        if os.path.isfile(os.path.join(root, "data", "STDmaps", "map.odmap")):
            return root
    return ""


def websocket_url(host):
    """ws://host:port from what the player typed; "" when nothing usable was typed."""
    host = (host or "").strip()
    if not host or " " in host:
        return ""
    if host.startswith(("ws://", "wss://")):
        return host
    if host.startswith(("http://", "https://")):
        host = host.partition("://")[2]
    return "ws://" + host.rstrip("/")


def _tools_dir():
    """The folder with make_nation_map.py, found beside the library; None leaves the library's own default."""
    here = os.path.dirname(os.path.abspath(os.environ.get("MYGRANT_LIB", ""))) if os.environ.get("MYGRANT_LIB") else ""
    folders = [os.environ.get("MYGRANT_TOOLS", "")]
    for base in (here, game_root(), os.path.join(game_root(), "lib")):
        if base:
            folders += [os.path.join(base, "tools"), os.path.join(base, "..", "tools"),
                        os.path.join(base, "..", "share", "mygrant", "tools")]
    for folder in folders:
        if folder and os.path.isfile(os.path.join(folder, "make_nation_map.py")):
            return os.path.abspath(folder)
    return None


class Crossplay:
    """One cross-play attempt at a time: prepare, start a bridge, hand over its invite."""

    def __init__(self, saves_dir=None):
        self.saves_dir = saves_dir or c.SAVES_DIR
        self.od_dir = ""
        self.host = ""
        self.token = ""          # a credential: kept in memory only, never written to disk
        self.player_name = "Player"
        self.phase = IDLE
        self.message = ""
        self.session = None
        self._lock = threading.Lock()
        self._worker = None
        self._cancelled = False
        self._prepare_result = None
        self._invite_taken = False
        self.load_settings()

    # -- what is remembered ------------------------------------------------

    def settings_path(self):
        return os.path.join(self.saves_dir, _SETTINGS_NAME)

    def data_dir(self):
        return os.path.join(self.saves_dir, _FOLDER_NAME)

    def load_settings(self):
        try:
            with open(self.settings_path(), encoding="utf-8") as stream:
                saved = json.load(stream)
        except (OSError, ValueError):
            return
        if isinstance(saved, dict):
            if isinstance(saved.get("od_dir"), str):
                self.od_dir = saved["od_dir"]
            if isinstance(saved.get("host"), str):
                self.host = saved["host"]

    def save_settings(self):
        try:
            os.makedirs(self.saves_dir, exist_ok=True)
            with open(self.settings_path(), "w", encoding="utf-8") as stream:
                json.dump({"od_dir": self.od_dir, "host": self.host}, stream, indent=2)
        except OSError:
            pass  # remembering is a convenience; the session itself does not need it

    # -- preparing -----------------------------------------------------------

    def _marker_path(self):
        return os.path.join(self.data_dir(), _MARKER_NAME)

    def _marker_wanted(self):
        return {"od_dir": od_install_root(self.od_dir), "mygrant": binding().version(),
                "gd5": c.GAME_VERSION}

    def is_prepared(self):
        if not available() or not od_install_root(self.od_dir):
            return False
        try:
            with open(self._marker_path(), encoding="utf-8") as stream:
                return json.load(stream) == self._marker_wanted()
        except (OSError, ValueError):
            return False

    def start_prepare(self):
        """Converts the maps on a worker thread. Returns an error sentence, or "" when started."""
        if not available():
            return "The cross-play library is not installed."
        if not od_install_root(self.od_dir):
            return "Choose the Open Doctrines folder first. It is the one that holds data/STDmaps."
        if self._worker and self._worker.is_alive():
            return "Preparing is still running. Wait for it to finish."
        wanted = self._marker_wanted()
        self._cancelled = False
        self._prepare_result = None
        self.phase, self.message = PREPARING, "Preparing cross-play data. This can take a minute."

        def work():
            result = ""
            try:
                os.makedirs(self.data_dir(), exist_ok=True)
                # A frozen build has no separate Python for the library's two helper scripts.
                python = "python3" if getattr(sys, "frozen", False) else None
                binding().prepare(wanted["od_dir"], game_root(), self.data_dir(),
                                  python=python, tools_dir=_tools_dir())
                with open(self._marker_path(), "w", encoding="utf-8") as stream:
                    json.dump(wanted, stream)
            except (binding().MygrantError, OSError) as exc:
                # Library boundary: its failure text is already a sentence.
                result = str(exc) or "Preparing failed."
            self._prepare_result = result

        self._worker = threading.Thread(target=work, name="crossplay-prepare", daemon=True)
        self._worker.start()
        return ""

    # -- the session ---------------------------------------------------------

    def start_session(self):
        """Starts the bridge toward the Open Doctrines host. Returns an error sentence, or "" when started."""
        if not available():
            return "The cross-play library is not installed."
        url = websocket_url(self.host)
        if not url:
            return "Enter the Open Doctrines host, for example example.org:27015."
        if not self.is_prepared():
            return "Prepare the cross-play data first."
        if self.session is not None:
            return "A cross-play session is already running."
        config = {"mode": "host_for_gd5", "od_server": url, "data_dir": self.data_dir(),
                  "player_name": self.player_name}
        if self.token.strip():
            config["od_token"] = self.token.strip()
        try:
            self.session = binding().start(**config)
        except binding().MygrantError as exc:
            self.phase, self.message = FAILED, str(exc)
            return str(exc)
        self._invite_taken = False
        self.phase, self.message = STARTING, "Starting the bridge."
        return ""

    def update(self):
        """Polled every frame. Moves the phase along; cheap."""
        if self.phase == PREPARING and self._worker and not self._worker.is_alive():
            if self._cancelled:
                self.phase, self.message = IDLE, ""
            elif self._prepare_result:
                self.phase, self.message = FAILED, self._prepare_result
            else:
                self.phase, self.message = IDLE, "Cross-play data is ready."
            self._worker = None
        elif self.phase == STARTING and self.session is not None:
            status = self.session.status()
            state = status.get("state", "")
            self.message = status.get("message", "") or self.message
            if state == "failed":
                self.phase = FAILED
                self.message = self.message or "The bridge stopped."
                self._release()
            elif state == "stopped":
                self.phase, self.message = STOPPED, self.message or "The bridge stopped."
                self._release()

    def session_status(self):
        """The library's raw status dict, or {}."""
        return self.session.status() if self.session is not None else {}

    def take_invite(self):
        """The gd5rt: invite once the bridge has one, and only once per session; else ""."""
        if self.session is None or self._invite_taken:
            return ""
        invite = self.session.status().get("gd5_invite") or ""
        if invite:
            self._invite_taken = True
        return invite

    def cancel_prepare(self):
        """Forgets a running preparation. The library cannot be interrupted, so the worker finishes unseen."""
        if self.phase == PREPARING:
            self._cancelled = True
            self.phase, self.message = IDLE, "Preparing was cancelled. It may still finish in the background."

    def _release(self):
        session, self.session = self.session, None
        if session is not None:
            session.close()

    def stop(self):
        """Ends the session if there is one. Safe to call any time, any number of times."""
        session = self.session
        if session is not None:
            try:
                session.stop()
            finally:
                self._release()
        if self.phase in (STARTING, FAILED):
            self.phase, self.message = IDLE, ""

    def running(self):
        return self.session is not None


_instance = None


def get():
    """The one Crossplay for this process (the library runs one session at a time)."""
    global _instance
    if _instance is None:
        _instance = Crossplay()
    return _instance


def stop_if_running():
    """Called when the player leaves multiplayer. Cheap and does nothing when cross-play was never used."""
    if _instance is not None:
        _instance.stop()
