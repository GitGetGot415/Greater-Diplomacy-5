"""Python binding for libmygrant (include/mygrant/mygrant.h), by ctypes.

Vendored from github.com/Pr1nted/mygrant v0.2.0 (bindings/python/mygrant.py). Only
_candidates() differs: it also looks in the game folder, three levels up.

    import mygrant
    mygrant.prepare(od_dir=..., gd5_dir=..., data_dir=...)       # once; slow, call from a thread
    s = mygrant.start(mode="join_gd5", gd5_invite="gd5rt:...", data_dir=...)
    s.status()      # {"state": "waiting_for_game", "local_url": "ws://127.0.0.1:27015", ...}
    s.stop()

The library is looked for in $MYGRANT_LIB, beside this file, in the game folder and in ../../build.
"""
import ctypes
import json
import os
import sys

ABI = 1
_lib = None


class MygrantError(RuntimeError):
    pass


def _candidates():
    here = os.path.dirname(os.path.abspath(__file__))
    names = {"darwin": ["libmygrant.dylib"], "win32": ["mygrant.dll", "libmygrant.dll"]}.get(sys.platform, ["libmygrant.so"])
    env = os.environ.get("MYGRANT_LIB")
    if env:
        yield env
    game = os.path.abspath(os.path.join(here, "..", "..", ".."))
    for d in (here, os.path.join(here, "lib"), game, os.path.join(game, "lib"), os.path.join(here, "..", "..", "build"), os.path.join(here, "..", "..", "lib")):
        for n in names:
            yield os.path.join(d, n)


def load(path=None):
    """Loads the library (once). Raises MygrantError when it is not there."""
    global _lib
    if _lib is not None:
        return _lib
    tried = [path] if path else list(_candidates())
    for p in tried:
        if p and os.path.exists(p):
            lib = ctypes.CDLL(p)
            lib.mygrant_version.restype = ctypes.c_char_p
            lib.mygrant_abi.restype = ctypes.c_int
            lib.mygrant_prepare.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)]
            lib.mygrant_start.restype = ctypes.c_void_p
            lib.mygrant_start.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)]
            lib.mygrant_status_json.restype = ctypes.c_char_p
            lib.mygrant_status_json.argtypes = [ctypes.c_void_p]
            lib.mygrant_stop.argtypes = [ctypes.c_void_p]
            lib.mygrant_free.argtypes = [ctypes.c_void_p]
            lib.mygrant_free_string.argtypes = [ctypes.c_void_p]
            if lib.mygrant_abi() != ABI:
                raise MygrantError("libmygrant speaks ABI %d, this binding ABI %d" % (lib.mygrant_abi(), ABI))
            _lib = lib
            return lib
    raise MygrantError("libmygrant not found (set MYGRANT_LIB); looked in: " + ", ".join(str(t) for t in tried))


def available():
    try:
        load()
        return True
    except MygrantError:
        return False


def version():
    return load().mygrant_version().decode()


def _take_error(err):
    if not err.value:
        return "unknown error"
    msg = ctypes.string_at(err.value).decode("utf-8", "replace")
    load().mygrant_free_string(err.value)
    return msg


def prepare(od_dir, gd5_dir, data_dir, units=False, python=None, tools_dir=None):
    """Converts the maps and writes the tables a session needs. Blocks."""
    cfg = {"od_dir": od_dir, "gd5_dir": gd5_dir, "data_dir": data_dir, "units": bool(units),
           "python": python or sys.executable}
    if tools_dir:
        cfg["tools_dir"] = tools_dir
    err = ctypes.c_void_p()
    if load().mygrant_prepare(json.dumps(cfg).encode(), ctypes.byref(err)) != 0:
        raise MygrantError(_take_error(err))


class Session:
    def __init__(self, handle):
        self._h = handle

    def status(self):
        if not self._h:
            return {"state": "stopped"}
        return json.loads(load().mygrant_status_json(self._h).decode("utf-8", "replace"))

    def stop(self):
        if self._h:
            load().mygrant_stop(self._h)

    def close(self):
        if self._h:
            load().mygrant_free(self._h)
            self._h = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def start(**config):
    """start(mode="join_gd5", gd5_invite=..., data_dir=...) or
    start(mode="host_for_gd5", od_server="ws://host:port", data_dir=...)."""
    err = ctypes.c_void_p()
    h = load().mygrant_start(json.dumps(config).encode(), ctypes.byref(err))
    if not h:
        raise MygrantError(_take_error(err))
    return Session(h)
