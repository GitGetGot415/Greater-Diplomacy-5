"""Single source of truth for 'are we running under pygbag/Pyodide in a browser'.

Pyodide/pygbag report sys.platform == "emscripten" at runtime; every other
target (Windows/macOS/Linux desktop, PyInstaller, py2app) reports its normal
platform string. Import IS_WEB instead of re-checking sys.platform so the
detection logic only ever lives in one place.
"""

# Browser helpers import platform after the web runtime supplies platform.window.


from pathlib import Path
import json
import shutil

import asyncio
from itertools import count
import os
import re
import ssl
import sys
import threading

from data.io.game_files import LOCAL_ASSETS_DIR, asset_source_root
from mod_loader import BASE_DIR

IS_WEB = sys.platform == "emscripten"

_NON_ASCII = re.compile(r"[^\x00-\x7f]")


def _js_unicode_escape(match):
    """Write one character as JavaScript \\u escapes, using surrogate pairs above U+FFFF."""
    units = match.group().encode("utf-16-be")
    return "".join(f"\\u{int.from_bytes(units[i:i + 2], 'big'):04x}" for i in range(0, len(units), 2))


def browser_js_source(source):
    """Return JavaScript source that reaches the browser unchanged through pygbag.

    pygbag 0.9.3 delivers each UTF-8 byte of a non-ASCII character as a
    separate Latin-1 character, so "×" reaches JavaScript as "Ã\\x97". Vendor
    synths compare such names with song data, so garbled source silently breaks
    playback. JavaScript reads a \\uXXXX escape as the original character in
    strings, regular expressions, and identifiers, and ignores it in comments.
    Pass every non-ASCII source through this function before platform.window.eval.
    """
    if re.search(r"\\[^\x00-\x7f]", source):
        raise ValueError(
            "Cannot escape JavaScript source with a backslash before a non-ASCII "
            "character; an added escape would change its meaning. Write that "
            "character as a \\u escape in the source."
        )
    return _NON_ASCII.sub(_js_unicode_escape, source)


# The browser calls the mixer and the song synths on the page's main thread,
# between game frames. A frame that takes longer than one audio buffer leaves a
# gap in the sound. Phones draw frames slowly, so Android uses a larger buffer:
# 4096 frames is about 0.09 seconds, which also delays each sound effect by
# that much. The pygame default of 512 frames is about 0.01 seconds.
ANDROID_MIXER_BUFFER_FRAMES = 4096


def is_android_browser():
    """Whether the web build runs on Android: the APK's WebView or a phone browser."""
    if not IS_WEB:
        return False
    import platform  # stdlib `platform`, patched by pygbag with `.window` on web
    return "Android" in str(platform.window.navigator.userAgent)


def detect_control_mode():
    """Choose startup controls; an explicit player preference overrides this guess."""
    if IS_WEB:
        import platform  # pygbag supplies the browser window only on web.
        navigator = platform.window.navigator
        agent = str(navigator.userAgent)
        # iPadOS can identify as macOS when requesting desktop websites.
        ipad_desktop = (str(navigator.platform) == "MacIntel"
                        and int(navigator.maxTouchPoints) > 1)
        return ("MOBILE" if ipad_desktop or any(
            name in agent for name in ("Android", "iPhone", "iPad", "iPod")) else "DESKTOP")
    return ("MOBILE" if sys.platform in ("android", "ios")
            or hasattr(sys, "getandroidapilevel") else "DESKTOP")


class LoadingSteps:
    """Keep a loading iterator's work total with the iterator, including nested loads."""

    def __init__(self, steps, total):
        self.steps = iter(steps)
        self.total = total

    def __iter__(self):
        return self

    def __next__(self):
        return next(self.steps)


def downloads_dir():
    """Where an exported file goes, and where an import dialog opens.

    `str(Path.home() / "Downloads")` was written out in six places across
    queries, edit_country and view_assets, each with its own local pathlib
    import. On web there is no real home directory to resolve, so callers
    write into the virtual FS and hand the result to download_file().
    """
    return str(Path.home() / "Downloads")


def available_memory():
    """Free physical memory in bytes, or None where the system does not report it."""
    if sys.platform == "win32":
        # Windows only: other systems have no kernel32.
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                        *((name, ctypes.c_ulonglong) for name in (
                            "total", "available", "total_page", "available_page",
                            "total_virtual", "available_virtual", "available_extended"))]

        status = MemoryStatus(length=ctypes.sizeof(MemoryStatus))
        return status.available if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) else None
    if "SC_AVPHYS_PAGES" in getattr(os, "sysconf_names", ()):
        return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    return None


def verified_https_context():
    """SSL context for desktop HTTPS requests that verifies servers with certifi's
    root certificates, which work even where Python has none installed, as on macOS."""
    # Desktop only: the web build has no certifi, and the browser checks certificates there.
    import certifi
    return ssl.create_default_context(cafile=certifi.where())


def run_background(fn, *args, **kwargs):
    """Fire-and-forget a unit of work without blocking the caller's frame.

    If `fn` is a coroutine function (contains `await asyncio.sleep(0)` at
    natural checkpoints), it's scheduled cooperatively:
    - Web: `asyncio.ensure_future` on the SAME event loop main.py's Controller.run()
      is already running on. Pyodide has no real OS threads, so this is what
      actually lets the loading bar animate and keeps the browser tab (and its
      audio scheduling) alive during heavy turn processing -- every `await`
      inside `fn` hands control back to the render loop for a frame.
    - Desktop: a daemon thread running its own private event loop (via
      `asyncio.run`), preserving the old fully-parallel behavior -- the render
      thread never has to wait for `fn`'s `await` points at all.

    Plain (non-async) `fn` keeps the old behavior: a daemon thread on desktop,
    or run synchronously right now on web (only safe for call sites that are
    already tolerant of that).
    """
    if asyncio.iscoroutinefunction(fn):
        if IS_WEB:
            asyncio.ensure_future(fn(*args, **kwargs))
        else:
            threading.Thread(target=lambda: asyncio.run(fn(*args, **kwargs)), daemon=True).start()
    elif IS_WEB:
        fn(*args, **kwargs)
    else:
        threading.Thread(target=fn, args=args, kwargs=kwargs, daemon=True).start()


_browser_fetch_ids = count()

# Defined once per page. The Android app adds GD5AndroidHttp (AndroidHttp.java),
# which sends the request natively: the provider needs no browser (CORS)
# permission, and a model server on the phone can use http://localhost.
# The result is ASCII JSON, so non-ASCII reply text reaches Python unchanged.
_FETCH_JS = r"""
if (!window.__gd5_http_request) {
    window.__gd5_http_request = (key, method, url, headers, body) => {
        const state = window[key] = {result: null, controller: null};
        state.finish = value => {
            state.result = JSON.stringify(value).replace(/[\u0080-\uffff]/g,
                c => '\\u' + c.charCodeAt(0).toString(16).padStart(4, '0'));
        };
        if (window.GD5AndroidHttp) {
            window.GD5AndroidHttp.request(key, method, url, JSON.stringify(headers), body);
            return;
        }
        state.controller = new AbortController();
        fetch(url, {method, headers, body, cache: 'no-store', credentials: 'omit',
                    signal: state.controller.signal})
            .then(async response => state.finish({status: response.status, text: await response.text()}))
            .catch(error => state.finish({error: String(error)}));
    };
    window.__gd5_http_done = (key, value) => {
        const state = window[key];
        if (state) state.finish(JSON.parse(value));
    };
    window.__gd5_http_abort = key => {
        const state = window[key];
        if (state && state.controller) state.controller.abort();
        else if (state && window.GD5AndroidHttp) window.GD5AndroidHttp.abort(key);
        delete window[key];
    };
}
"""


async def browser_fetch_text(url, *, method="GET", headers=None, body=None, timeout=3):
    """Send one HTTP request without blocking the web game. Returns (status, text).

    Browser networking also serves Android's WebView, where the app sends the
    request (see _FETCH_JS). Keep each request's result separate, and abort
    unfinished requests on timeout or task cancellation. `body` is text, and a
    `timeout` of None waits until the request ends.
    """
    import platform  # pygbag supplies platform.window only in the browser.

    platform.window.eval(_FETCH_JS)
    # pygbag garbles non-ASCII text on its way to JavaScript, and a prompt can
    # contain it. json.dumps writes it as ASCII \u escapes.
    key = json.dumps(f"__gd5_fetch_{next(_browser_fetch_ids)}")
    platform.window.eval(f"window.__gd5_http_request({key}, {json.dumps(method)}, {json.dumps(url)}, "
                         f"{json.dumps(headers or {})}, {json.dumps(body)})")
    try:
        async with asyncio.timeout(timeout):
            while True:
                result_json = platform.window.eval(f"window[{key}].result")
                if result_json:
                    result = json.loads(result_json)
                    if "error" in result:
                        raise OSError(result["error"])
                    return result["status"], result["text"]
                await asyncio.sleep(0.1)
    finally:
        platform.window.eval(f"window.__gd5_http_abort({key})")


_download_js_defined = False
_download_ids = count()


def download_file(path, on_result=None):
    """Send a file from the browser's virtual filesystem to the user's real
    Downloads folder, or Android's system Save As picker (web only; no-op on
    desktop, where files are just written to a real path directly).

    on_result(status, error) runs after the download is requested or Android
    finishes writing. Status is downloaded, saved, cancelled, or error.

    `path` is a path inside the virtual FS (e.g. a relative path from the
    current working directory), not a real host path -- there is no such
    thing on web.

    pygbag ships a JS helper for exactly this (MM.download(), used by its own
    built-in xterm "rx" console command), but pygbag 0.9.3's bundled copy has
    a genuine bug: dl_blob(blob) only declares a `blob` parameter yet
    references a bare `filename` in its body, so calling MM.download(path)
    always throws "filename is not defined" (confirmed by pulling pygbag's
    own pythons.js from its CDN). So instead of relying on their broken
    helper, we define our own corrected version once via platform.window.eval
    and call that -- same approach (Blob + temporary <a download> click),
    minus the bug.
    """
    if not IS_WEB:
        return
    global _download_js_defined
    import platform  # stdlib `platform`, patched by pygbag with `.window` on web
    if not _download_js_defined:
        platform.window.eval("""
            window.__gd5_download_results = {};
            window.__gd5_download_done = function(id, status, error) {
                if (Object.prototype.hasOwnProperty.call(window.__gd5_download_results, id) && window.__gd5_download_results[id] === null) {
                    window.__gd5_download_results[id] = JSON.stringify({status: status, error: error});
                }
            };
            window.__gd5_download = function(diskfileJson, filenameJson, id) {
                var diskfile = JSON.parse(diskfileJson), filename = JSON.parse(filenameJson);
                window.__gd5_download_results[id] = null;
                if (window.GD5AndroidFiles) {
                    // Stage bounded chunks across the Java bridge, yielding between chunks.
                    // A save with a long history must not become one huge base64 message.
                    (async function() {
                        var bridge = window.GD5AndroidFiles;
                        try {
                            if (!bridge.beginExport(id, filename)) return;
                            var stream = FS.open(diskfile, 'r');
                            try {
                                const CHUNK_BYTES = 16384;
                                var buffer = new Uint8Array(CHUNK_BYTES);
                                var size;
                                while ((size = FS.read(stream, buffer, 0, buffer.length)) > 0) {
                                    var encoded = btoa(String.fromCharCode.apply(null, buffer.subarray(0, size)));
                                    if (!bridge.appendExport(id, encoded)) return;
                                    await new Promise(resolve => setTimeout(resolve, 0));
                                }
                            } finally {
                                FS.close(stream);
                            }
                            bridge.finishExport(id);
                        } catch (error) {
                            window.__gd5_download_done(id, 'error', String(error));
                            bridge.cancelExport(id);
                        }
                    })();
                    return;
                }
                try {
                    var blob = new Blob([FS.readFile(diskfile)]);
                    var elem = window.document.createElement('a');
                    elem.href = window.URL.createObjectURL(blob);
                    elem.download = filename;
                    document.body.appendChild(elem);
                    elem.click();
                    document.body.removeChild(elem);
                    window.__gd5_download_done(id, 'downloaded', '');
                } catch (error) {
                    window.__gd5_download_done(id, 'error', String(error));
                }
            };
        """)
        _download_js_defined = True
    # pygbag garbles non-ASCII text on its way to JavaScript, and export names
    # can contain it. json.dumps writes it as ASCII \u escapes.
    request_id = f"download_{next(_download_ids)}"
    platform.window.__gd5_download(json.dumps(path), json.dumps(os.path.basename(path)), request_id)
    result_key = f"window.__gd5_download_results[{json.dumps(request_id)}]"

    def finish(result_json):
        platform.window.eval(f"delete {result_key}")
        result = json.loads(result_json)
        if on_result:
            on_result(result["status"], result["error"])

    result_json = platform.window.eval(result_key)
    if result_json:
        finish(result_json)
    else:
        async def wait_for_download():
            # The user can take as long as needed in Android's system picker.
            while True:
                result_json = platform.window.eval(result_key)
                if result_json:
                    finish(result_json)
                    return
                await asyncio.sleep(0.1)
        run_background(wait_for_download)


_upload_js_defined = False


def pick_upload_file(on_result, extensions=None, multiple=False):
    """Opens the browser's native file picker (web only) so the user can
    choose real file(s) from their own machine, then calls on_result with a
    virtual-FS path (or list of paths, if `multiple`) whose basename(s) match
    what was picked -- or None/[] if the picker was cancelled. No-op call
    (immediately on_result(None)) on desktop, where the real file browser is
    used instead.

    `extensions` is a list like [".zip"], used as the input's `accept` filter.

    Self-contained via platform.window.eval(), same reasoning as
    download_file: pygbag's own upload path (webbrowser.open_file +
    EventTarget) relays picked-file data through Python-exec'd, JSON-in-JSON
    encoded strings we can't fully verify without a live browser -- given we
    already hit one real bug in pygbag's bundled JS for downloads, this stays
    in code we control. The wait-for-a-JS-flag polling loop below mirrors the
    exact pattern pygbag's own boot code already uses to wait for user media
    engagement (`while not platform.window.MM.UME: await asyncio.sleep(.1)`),
    confirmed to work in this runtime.
    """
    if not IS_WEB:
        on_result([] if multiple else None)
        return

    global _upload_js_defined
    import platform  # stdlib `platform`, patched by pygbag with `.window` on web

    if not _upload_js_defined:
        platform.window.eval(
            "window.__gd5_pick_file = function(accept, multiple) {"
            "  window.__gd5_upload_ready = false;"
            "  window.__gd5_upload_names = null;"
            "  var inp = document.createElement('input');"
            "  inp.type = 'file';"
            "  inp.accept = accept;"
            "  inp.multiple = multiple;"
            "  function finish(names) {"
            "    window.__gd5_upload_names = names ? JSON.stringify(names) : null;"
            "    window.__gd5_upload_ready = true;"
            "  }"
            "  inp.addEventListener('change', function() {"
            "    var files = Array.from(inp.files);"
            "    if (!files.length) { finish(null); return; }"
            "    var names = []; var remaining = files.length;"
            "    files.forEach(function(file, idx) {"
            "      var fr = new FileReader();"
            "      fr.onload = function() {"
            "        FS.writeFile('/tmp/gd5_upload_' + idx, new Uint8Array(fr.result));"
            "        names[idx] = file.name;"
            "        remaining -= 1;"
            "        if (remaining === 0) finish(names);"
            "      };"
            "      fr.readAsArrayBuffer(file);"
            "    });"
            "  }, { once: true });"
            "  inp.addEventListener('cancel', function() { finish(null); }, { once: true });"
            "  inp.click();"
            "};"
        )
        _upload_js_defined = True

    accept = ",".join(extensions) if extensions else ""
    platform.window.__gd5_pick_file(accept, multiple)

    async def _wait_for_upload():
        # ~120s safety net in case a browser doesn't fire "cancel" on an
        # abandoned file picker, so this can't hang forever.
        for _ in range(1200):
            if platform.window.__gd5_upload_ready:
                break
            await asyncio.sleep(0.1)

        names_json = platform.window.__gd5_upload_names
        if not names_json:
            on_result([] if multiple else None)
            return

        names = json.loads(names_json)
        paths = []
        for idx, name in enumerate(names):
            src = f"/tmp/gd5_upload_{idx}"
            dest = os.path.join("/tmp", name)
            try:
                shutil.move(src, dest)
            except OSError:
                dest = src
            paths.append(dest)

        on_result(paths if multiple else paths[0])

    run_background(_wait_for_upload)


_persist_js_defined = False

# pygbag 0.9.3's bundled cpython3.12 WASM build only links MEMFS in
# (FS.filesystems === {MEMFS}), confirmed by pulling its main.js from pygbag's
# own CDN -- IDBFS/NODEFS aren't compiled in, so the usual
# FS.mount(FS.filesystems.IDBFS, ...) recipe isn't available here. Everything
# MEMFS writes (saves, tournament exports, ...) lives only in tab memory and
# is gone the moment the tab closes or reloads.
#
# Instead of a real mounted filesystem, this reimplements just enough of it by
# hand on top of the raw browser IndexedDB API (always available, no FS
# support needed beyond plain MEMFS reads/writes): push walks a directory in
# MEMFS and mirrors each file into an IndexedDB object store keyed by path;
# pull does the reverse. Same platform.window.eval + polled-ready-flag idiom
# as download_file/pick_upload_file above.
_PERSIST_JS = """
window.__gd5_idb_open = function() {
  return new Promise(function(resolve, reject) {
    if (window.__gd5_idb_db) { resolve(window.__gd5_idb_db); return; }
    var req = indexedDB.open('gd5_persist', 1);
    req.onupgradeneeded = function(e) {
      var db = e.target.result;
      if (!db.objectStoreNames.contains('files')) db.createObjectStore('files');
    };
    req.onsuccess = function(e) { window.__gd5_idb_db = e.target.result; resolve(e.target.result); };
    req.onerror = function(e) { reject(e.target.error); };
  });
};

window.__gd5_persist_push = function(root, excludedJson, preserveDirectories) {
  var excluded = JSON.parse(excludedJson || '[]');
  window.__gd5_persist_push_ready = false;
  window.__gd5_idb_open().then(function(db) {
    var tx = db.transaction('files', 'readwrite');
    var store = tx.objectStore('files');
    var prefix = root + '/';

    function walk(dir) {
      var entries;
      try { entries = FS.readdir(dir); } catch (e) { return; }
      entries.forEach(function(name) {
        if (name === '.' || name === '..') return;
        if (dir === root && excluded.indexOf(name) !== -1) return;
        var full = dir + '/' + name;
        var st;
        try { st = FS.stat(full); } catch (e) { return; }
        if (FS.isDir(st.mode)) {
          // Music preserves empty albums. Other roots keep their byte-only records,
          // which the independent early mod loader also reads.
          if (preserveDirectories) store.put(null, full);
          walk(full);
        } else {
          try { store.put(FS.readFile(full), full); } catch (e) {}
        }
      });
    }

    // Drop whatever was stored for this root before writing it back, so a
    // rename/delete on the MEMFS side doesn't leave an orphaned copy behind.
    var stale = [];
    var cur = store.openCursor();
    cur.onsuccess = function(e) {
      var cursor = e.target.result;
      if (cursor) {
        if (cursor.key.indexOf(prefix) === 0) stale.push(cursor.key);
        cursor.continue();
      } else {
        stale.forEach(function(k) { store.delete(k); });
        walk(root);
      }
    };
    tx.oncomplete = function() { window.__gd5_persist_push_ready = true; };
    tx.onerror = function() { window.__gd5_persist_push_ready = true; };
  }).catch(function() { window.__gd5_persist_push_ready = true; });
};

window.__gd5_persist_pull = function(root, excludedJson) {
  var excluded = JSON.parse(excludedJson || '[]');
  window.__gd5_persist_pull_ready = false;
  window.__gd5_idb_open().then(function(db) {
    var tx = db.transaction('files', 'readonly');
    var store = tx.objectStore('files');
    var prefix = root + '/';
    var req = store.openCursor();
    req.onsuccess = function(e) {
      var cursor = e.target.result;
      if (cursor) {
        var path = cursor.key;
        if (path.indexOf(prefix) === 0 && excluded.indexOf(path.slice(prefix.length).split('/')[0]) === -1) {
          var dir = path.substring(0, path.lastIndexOf('/'));
          try { FS.mkdirTree(dir); } catch (e) {}
          try {
            if (cursor.value === null) FS.mkdirTree(path);
            else FS.writeFile(path, new Uint8Array(cursor.value));
          } catch (e) {}
        }
        cursor.continue();
      }
    };
    tx.oncomplete = function() { window.__gd5_persist_pull_ready = true; };
    tx.onerror = function() { window.__gd5_persist_pull_ready = true; };
  }).catch(function() { window.__gd5_persist_pull_ready = true; });
};
"""


def _ensure_persist_js():
    global _persist_js_defined
    if _persist_js_defined:
        return
    import platform  # stdlib `platform`, patched by pygbag with `.window` on web
    platform.window.eval(_PERSIST_JS)
    _persist_js_defined = True


CHARACTERS_DIR = f"{asset_source_root(BASE_DIR, LOCAL_ASSETS_DIR)}/characters"

#: Portraits imported via the "+ Add New" tile live here, one level under
#: CHARACTERS_DIR, so discover_character_images() picks them up for free.
CUSTOM_SUBDIR = "Custom"


def _persisted_roots():
    # Lazy import: data.constants imports IS_WEB from this module, so this
    # module can't import data.constants back at top level.
    import data.constants as c
    custom_characters_dir = os.path.join(CHARACTERS_DIR, CUSTOM_SUBDIR)
    return (c.SAVES_DIR, c.TOURNAMENT_SAVES_DIR, c.SCENARIOS_CUSTOM_DIR, c.MODS_DIR,
            custom_characters_dir, c.MUSIC_DIR)


def _persisted_exclusions(root):
    # Same circular dependency boundary as _persisted_roots above.
    import data.constants as c
    return json.dumps(c.UNDELETABLE_ALBUMS if root == c.MUSIC_DIR else [])


async def restore_persisted_dir(root):
    """Pulls a directory previously pushed by sync_persisted_dir() back out of
    IndexedDB and into pygbag's in-memory FS (web only; no-op on desktop,
    where it's already real files on disk).

    Must be awaited before anything reads `root` -- called once per persisted
    directory at startup, before Controller() is constructed (see main.py).
    """
    if not IS_WEB:
        return
    # Local import: pygbag's browser-only platform module, not the standard library one.
    import platform
    _ensure_persist_js()
    # Absolute, not the bare "saves"/"tournament_saves" passed in: pygbag's cwd
    # has been observed to drift during play (e.g. while loading an asset by a
    # relative path), confirmed by pulling FS.cwd() mid-session in a real
    # browser -- a relative root here would silently start reading/writing
    # under whatever directory happened to be current instead of the repo
    # root. Resolving once, right here, keeps push and pull pointed at the
    # same place regardless of what cwd does elsewhere.
    platform.window.__gd5_persist_pull(os.path.abspath(root), _persisted_exclusions(root))
    for _ in range(200):  # ~20s safety net, mirrors the upload-picker pattern above
        if platform.window.__gd5_persist_pull_ready:
            break
        await asyncio.sleep(0.1)


def sync_persisted_dir(root):
    """Mirrors `root` (as it currently stands in pygbag's in-memory FS) into
    IndexedDB, so a save/rename/delete under it survives closing the tab.

    Web-only and a no-op unless `root` is one of the directories restored at
    startup (see _persisted_roots/restore_persisted_dir) -- calling this on
    some other directory would just leave an orphaned copy in IndexedDB that
    nothing ever reads back. Fire-and-forget: the browser's own IndexedDB
    transaction queue outlives this call, so callers don't need to await it.
    """
    if not IS_WEB or root not in _persisted_roots():
        return
    # Local import: pygbag's browser-only platform module, not the standard library one.
    import platform
    # constants imports IS_WEB from this module; defer this import as above.
    import data.constants as c
    _ensure_persist_js()
    # See the matching comment in restore_persisted_dir: resolve to an
    # absolute path so this can't silently target the wrong directory if
    # cwd has drifted since boot.
    platform.window.__gd5_persist_push(
        os.path.abspath(root), _persisted_exclusions(root), root == c.MUSIC_DIR)
