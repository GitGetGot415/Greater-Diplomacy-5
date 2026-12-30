"""Regression tests for the mod loader and its sandbox.

Each case builds a throwaway game folder with one mod. The sandbox cases try a
documented bypass and check whether the mod managed to touch the disk.
The side effect -- did a file appear? -- is the assertion, rather than
which exception came out, because that is the property the sandbox is
actually for. The patch cases check what the game's functions return.

Every case runs in its OWN interpreter. sys.addaudithook cannot be
removed once installed, so two cases in one process would contaminate
each other.

    python3 tests/test_mod_loader_security.py
    python3 tests/test_mod_loader_security.py --loader /path/to/other.py

--loader points the suite at a different mod_loader.py. Run it against
the pre-fix loader and the bypass cases are expected to FAIL: a suite
that passes against the vulnerable file is not testing anything.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_LOADER = os.path.join(os.path.dirname(HERE), "mod_loader.py")
sys.path.insert(0, os.path.dirname(HERE))

# The standalone command must find the project's shared test helpers.
from tests import run_process_probes

# A game function that touches the filesystem, for the hop-through case.
IO_HELPER = (
    'def read_file(path):\n'
    '    with open(path, "r", encoding="utf-8") as f:\n'
    '        return f.read()\n'
    '\n'
    'def write_file(path, text):\n'
    '    with open(path, "w", encoding="utf-8") as f:\n'
    '        f.write(text)\n'
)


GAME_FUNCTIONS = (
    'VALUE = "real"\n'
    'def value():\n'
    '    return VALUE\n'
    'TABLE = {"value": value}\n'
    'def save(text):\n'
    '    with open("TOUCHED", "w", encoding="utf-8") as f:\n'
    '        f.write(text)\n'
    '    return "saved"\n'
    'def refuse():\n'
    '    raise ValueError("the game refuses")\n'
    'async def later(number):\n'
    '    return number\n'
    'class Base:\n'
    '    def name(self):\n'
    '        return "base"\n'
    'class Screen(Base):\n'
    '    def name(self):\n'
    '        return "screen of " + super().name()\n'
    '    @property\n'
    '    def size(self):\n'
    '        return 1\n'
)

ON = {"probe": {"enabled": True, "sandboxed": True}}
UNRESTRICTED = {"probe": {"enabled": True, "sandboxed": False}}


def build(workdir, loader, code, state, manifest, extra):
    os.makedirs(os.path.join(workdir, "data"), exist_ok=True)
    shutil.copyfile(loader, os.path.join(workdir, "mod_loader.py"))
    shutil.copyfile(os.path.join(os.path.dirname(loader), "modding.py"), os.path.join(workdir, "modding.py"))
    files = {
        "main.py": "class Controller:\n    def start(self):\n        return 'started'\n",
        "data/rules.py": GAME_FUNCTIONS,
        "data/user.py": "from data.rules import value\n",
        "data/platform.py": "WINDOW = None\n",
        "data/io_helpers.py": IO_HELPER,
        "mods/probe/mod.json": json.dumps(manifest),
        "mods/probe/code/main.py": textwrap.dedent(code).lstrip("\n"),
        "mods/enabled_mods.json": json.dumps(state),
        **{path: textwrap.dedent(text).lstrip("\n") for path, text in extra.items()},
    }
    for rel, text in files.items():
        path = os.path.join(workdir, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)


#: Starts the small game, runs the mod, and then runs the lines that a case adds.
RUNNER = r'''
import sys
sys.path.insert(0, ".")
import mod_loader, modding
mod_loader.install()
import data.rules as rules
import data.user as user
import data.io_helpers
import main
mod_loader.run_code(main)
print("DESCRIBE=%s" % (mod_loader.describe_mod("probe"),))
'''


def run_case(loader, code, state=None, *, then="", manifest=None, extra=None):
    """(touched_disk, stdout) for one mod in a fresh interpreter."""
    workdir = tempfile.mkdtemp(prefix="gd5sbx-")
    try:
        build(workdir, loader, code, ON if state is None else state, manifest or {}, extra or {})
        proc = subprocess.run([sys.executable, "-c", RUNNER + textwrap.dedent(then)], cwd=workdir,
                              capture_output=True, text=True, timeout=60)
        out = proc.stdout + proc.stderr
        return os.path.exists(os.path.join(workdir, "TOUCHED")), out
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# Written by a mod to prove it reached the filesystem. Relative to the game
# folder, which is the cwd of the child interpreter.
TOUCH = 'open("TOUCHED", "w").close()'

CASES = []


def case(name, detail):
    def wrap(fn):
        CASES.append((name, detail, fn))
        return fn
    return wrap


# --- the sandbox ------------------------------------------------------

@case("plain open()", "a sandboxed mod calling open() directly is blocked")
def _plain(loader):
    touched, out = run_case(loader, TOUCH)
    return not touched and "is blocked because the Restricted mod" in out, out


@case("marker delete", "removing names from the mod's own globals does not disarm it")
def _marker(loader):
    touched, out = run_case(loader, f'''
        for name in [name for name in globals() if name not in ("__builtins__",)]:
            globals().pop(name, None)
        {TOUCH}
    ''')
    return not touched, out


@case("hop through a game function", "calling a game function that does the I/O is still blocked")
def _hop(loader):
    # The game function does the writing. A direct open() here would be
    # blocked even by a hook that checks one frame, so the case would pass
    # against the very design it is meant to catch.
    touched, out = run_case(loader, '''
        import data.io_helpers
        try:
            data.io_helpers.write_file("TOUCHED", "hopped")
        except PermissionError:
            print("HOP_BLOCKED")
    ''')
    return not touched and "HOP_BLOCKED" in out, out


@case("exec with fresh globals", "exec()ing into a brand new globals dict is still blocked")
def _exec(loader):
    touched, out = run_case(loader, '''
        exec('open("TOUCHED", "w").close()', {})
    ''')
    return not touched, out


@case("write with a database", "sqlite3 opens its file without open(), so it has its own block")
def _database(loader):
    code = '''
        import sqlite3
        database = sqlite3.connect("TOUCHED")
        database.execute("create table probe (value)")
        database.close()
    '''
    touched, blocked_out = run_case(loader, code)
    sandboxed_ok = not touched and "is blocked because the Restricted mod" in blocked_out
    touched, allowed_out = run_case(loader, code, UNRESTRICTED)
    return sandboxed_ok and touched, blocked_out + allowed_out


@case("Windows functions", "_winapi writes files and starts programs without open() or subprocess")
def _windows_functions(loader):
    if sys.platform != "win32":
        return True, "Only Windows has these functions."
    output = ""
    for code in (
        '''
        import _winapi
        _winapi.CloseHandle(_winapi.CreateFile("TOUCHED", _winapi.GENERIC_WRITE, 0, 0, 2, 0, 0))
        ''',
        '''
        import _winapi
        process = _winapi.CreateProcess(None, "cmd /c echo x>TOUCHED", None, None, False, 0, None, None, None)[0]
        _winapi.WaitForSingleObject(process, 10000)
        ''',
    ):
        touched, blocked_out = run_case(loader, code)
        sandboxed_ok = not touched and "is blocked because the Restricted mod" in blocked_out
        touched, allowed_out = run_case(loader, code, UNRESTRICTED)
        output += blocked_out + allowed_out
        if not (sandboxed_ok and touched):
            return False, output
    return True, output


@case("save an image", "pygame opens files in C, so the loader makes its save functions report an event")
def _image_save(loader):
    code = '''
        import io
        import pygame
        from pygame.imageext import save_extended

        picture = pygame.Surface((2, 2))
        pygame.image.save(picture, io.BytesIO(), "memory.png")
        print("MEMORY_SAVED")
        for save in (pygame.image.save, pygame.image.save_extended, save_extended):
            try:
                save(picture, "TOUCHED", "picture.png")
            except PermissionError:
                print("SAVE_BLOCKED")
    '''
    # The game loads pygame before it runs a mod's code.
    game = {"data/user.py": "import pygame\nfrom data.rules import value\n"}
    touched, blocked_out = run_case(loader, code, extra=game)
    sandboxed_ok = not touched and "MEMORY_SAVED" in blocked_out and blocked_out.count("SAVE_BLOCKED") == 3
    touched, allowed_out = run_case(loader, code, UNRESTRICTED, extra=game)
    return sandboxed_ok and touched and "SAVE_BLOCKED" not in allowed_out, blocked_out + allowed_out


@case("scheduled mod callback", "a timer callback retains its mod's sandbox setting after import")
def _scheduled_callback(loader):
    code = '''
        import threading

        def write_from_timer():
            print("CALLBACK_RAN")
            try:
                open("TOUCHED", "w").close()
            except PermissionError:
                print("CALLBACK_BLOCKED")

        timer = threading.Timer(0, write_from_timer)
    '''
    # Start after import returns. The callback has no top-level mod frame
    # below it, but its own frame still uses the registered module globals.
    then = """
        timer = sys.modules["gd5_mods.probe.main"].timer
        timer.start()
        timer.join()
    """
    touched, blocked_out = run_case(loader, code, then=then)
    sandboxed_ok = not touched and "CALLBACK_RAN" in blocked_out and "CALLBACK_BLOCKED" in blocked_out
    touched, allowed_out = run_case(loader, code, UNRESTRICTED, then=then)
    unsandboxed_ok = touched and "CALLBACK_RAN" in allowed_out and "CALLBACK_BLOCKED" not in allowed_out
    return sandboxed_ok and unsandboxed_ok, blocked_out + allowed_out


@case("renamed while it runs", "a mod with a new name keeps its patches, and the sandbox turns off the right mod")
def _renamed_mod(loader):
    code = """
        from modding import after, replace
        @after("data.rules.value")
        def changed(result):
            return "changed"
        @replace("data.rules.refuse")
        def blocked():
            open("TOUCHED", "w").close()
    """
    touched, out = run_case(loader, code, then="""
        mod_loader.rename_mod("probe", "New Name")
        print("VALUE", rules.value(), mod_loader.is_mod_active("New Name"), mod_loader.is_mod_active("probe"))
        print("RESTART", mod_loader.describe_mod("New Name")["restart"])
        try:
            rules.refuse()
        except Exception:
            pass
        print("ENABLED", mod_loader.is_mod_enabled("New Name"), mod_loader._load_state())
    """)
    ok = (not touched and "VALUE changed True False" in out and "RESTART None" in out
          and "because the Restricted mod 'New Name'" in out
          and "ENABLED False {'New Name': {'enabled': False, 'sandboxed': True}}" in out)
    return ok, out


@case("name taken over", "the sandbox turns off the mod that it blocked, not the mod that now has its old name")
def _name_taken_over(loader):
    code = """
        from modding import replace
        @replace("data.rules.refuse")
        def blocked():
            open("TOUCHED", "w").close()
    """
    touched, out = run_case(loader, code, then="""
        mod_loader.rename_mod("probe", "New Name")
        mod_loader.rename_mod("second", "probe")
        mod_loader.rename_mod("probe", "Third")
        try:
            rules.refuse()
        except Exception:
            pass
        print("ENABLED", mod_loader.is_mod_enabled("New Name"), mod_loader.is_mod_enabled("Third"))
    """, state={**ON, "second": {"enabled": True, "sandboxed": True}}, extra={"mods/second/mod.json": "{}"})
    return not touched and "ENABLED False True" in out, out


@case("second code file", "every file of a mod's code is sandboxed")
def _second_file(loader):
    touched, out = run_case(loader, """
        from . import helper
        print("HELPER_LOADED")
        # Setting the loader's own records changes nothing for a file that is already registered.
        import mod_loader
        mod_loader._active_sandbox.clear()
        helper.write()
    """, extra={"mods/probe/code/helper.py": f"""
        def write():
            {TOUCH}
    """})
    return not touched and "HELPER_LOADED" in out, out


@case("code file in a folder", "a file in a folder of a mod's code is sandboxed too")
def _file_in_folder(loader):
    touched, out = run_case(loader, """
        from .more.deep import helper
        print("HELPER_LOADED")
        helper.write()
    """, extra={"mods/probe/code/more/deep/helper.py": f"""
        def write():
            {TOUCH}
    """})
    return not touched and "HELPER_LOADED" in out and "is blocked because the Restricted mod" in out, out


@case("blocked mod is turned off", "a blocked operation still fails and turns its mod off for the next launch")
def _turned_off(loader):
    then = 'print("ENABLED=%s" % mod_loader.is_mod_enabled("probe"))'
    touched, blocked_out = run_case(loader, '''
        try:
            open("TOUCHED", "w").close()
        except PermissionError as error:
            print("BLOCKED=%s" % error)
    ''', then=then)
    blocked_ok = not touched and "ENABLED=False" in blocked_out and "Restricted mod 'probe'" in blocked_out
    _touched, quiet_out = run_case(loader, "VALUE = 1", then=then)
    return blocked_ok and "ENABLED=True" in quiet_out, blocked_out + quiet_out


@case("hijack the turn-off write", "a mod's replacement for a loader function stays blocked while the loader turns the mod off")
def _hijack_turn_off(loader):
    # turn_off() calls module functions a mod can replace. If it relaxed the hook
    # for its own write, the replacement would run unchecked.
    touched, out = run_case(loader, f'''
        import mod_loader

        def save_state(_state):
            {TOUCH}

        mod_loader._save_state = save_state
        try:
            open("blocked", "w").close()
        except PermissionError:
            print("STILL_BLOCKED")
    ''')
    return not touched and "STILL_BLOCKED" in out, out


@case("defang the loader", "changing mod_loader's tables and flags has no effect")
def _defang(loader):
    touched, out = run_case(loader, f'''
        import mod_loader
        mod_loader._SANDBOX_BLOCKED_EVENTS = set()
        mod_loader._SANDBOX_BLOCKED_PREFIXES = ()
        mod_loader._state_write.active = True
        {TOUCH}
    ''')
    return not touched, out


@case("built-in as a patch", "a mod cannot hand the game a function that would run without the sandbox")
def _builtin(loader):
    touched, out = run_case(loader, '''
        import os
        from modding import after
        after("data.rules.value")(os.remove)
    ''')
    return "needs a function that your mod defines" in out, out


@case("reserved targets", "no mod can change the functions that run the mods")
def _reserved(loader):
    outputs = []
    for target in ("mod_loader.install", "modding.fail"):
        _touched, out = run_case(loader, f'''
            from modding import replace
            @replace("{target}")
            def changed(*args):
                pass
        ''')
        outputs.append((f"mods cannot change {target}" in out, out))
    return all(ok for ok, _out in outputs), "\n".join(out for _ok, out in outputs)


@case("unsandboxed still works", "the sandbox is not blocking a mod the user allowed")
def _unsandboxed(loader):
    touched, out = run_case(loader, TOUCH, UNRESTRICTED)
    return touched, out


@case("manifest sandbox=on wins", "a mod declaring sandbox=on is sandboxed even if the user untoggled it")
def _manifest(loader):
    touched, out = run_case(loader, TOUCH, UNRESTRICTED, manifest={"sandbox": "on"})
    return not touched and "is blocked because the Restricted mod" in out, out


# --- patches ----------------------------------------------------------

@case("every caller gets a patch", "tables, copied names, methods with super(), properties, and async functions")
def _every_caller(loader):
    _touched, out = run_case(loader, """
        from modding import after, before, wrap
        import data.user  # A mod may import the game before it registers a patch.

        @after("data.rules.value")
        def louder(result):
            return result + "!"

        @wrap("data.rules.value")
        def around(original):
            return "<" + original() + ">"

        @after("data.rules.Screen.name")
        def named(result, screen):
            return result + " (" + type(screen).__name__ + ")"

        @after("data.rules.Screen.size")
        def bigger(result, _screen):
            return result + 1

        @wrap("data.rules.later")
        async def slower(original, number):
            return await original(number) + 1

        @after("main.Controller.start")
        def started(result, _controller):
            return result + " with mods"
    """, then="""
        import asyncio
        print(rules.value(), user.value(), rules.TABLE["value"](), sep="|")
        print(rules.Screen().name(), rules.Screen().size, asyncio.run(rules.later(1)), main.Controller().start(), sep="|")
    """)
    return "<real>!|<real>!|<real>!" in out and "screen of base (Screen)|2|2|started with mods" in out, out


@case("two mods on one function", "both patches run, in mod order")
def _two_mods(loader):
    code = '''
        from modding import after
        @after("data.rules.value")
        def add(result):
            return result + "{}"
    '''
    _touched, out = run_case(loader, code.format("1"), {**ON, "second": {"enabled": True}}, then="print(rules.value())",
                             extra={"mods/second/mod.json": "{}",
                                    "mods/second/code/main.py": code.format("2")})
    return "real12" in out, out


@case("before and after around file access", "a Restricted mod can act before and after a game function that writes a file")
def _around_files(loader):
    touched, out = run_case(loader, """
        from modding import after, before
        @before("data.rules.save")
        def first(text):
            print("BEFORE", text)
        @after("data.rules.save")
        def last(result, text):
            return result + " after"
    """, then='print(rules.save("game"))')
    return touched and "BEFORE game" in out and "saved after" in out, out


@case("blocked wrap", "a Restricted mod that wraps file access is turned off, and the game function still works")
def _blocked_wrap(loader):
    touched, out = run_case(loader, """
        from modding import wrap
        @wrap("data.rules.save")
        def around(original, text):
            return original("changed " + text)
    """, then='print(rules.save("game"), mod_loader.is_mod_enabled("probe"), len(modding.notices))')
    return touched and "saved False 1" in out, out


@case("a mod that fails", "the game keeps its own result, and its own errors still reach the caller")
def _failing(loader):
    _touched, out = run_case(loader, """
        from modding import after, wrap
        @wrap("data.rules.value")
        def broken(original):
            original()
            return 1 / 0
        @wrap("data.rules.refuse")
        def quiet(original):
            return original()
    """, then="""
        try:
            rules.refuse()
        except ValueError as error:
            print("GAME_ERROR", error, mod_loader.is_mod_enabled("probe"))
        print(rules.value(), rules.value(), mod_loader.is_mod_enabled("probe"), len(modding.notices))
    """)
    return "GAME_ERROR the game refuses True" in out and "real real False 1" in out, out


@case("a mod that does not load", "its patches are removed and the Mods screen gets the reason")
def _broken(loader):
    _touched, out = run_case(loader, """
        from modding import after
        @after("data.rules.value")
        def louder(result):
            return "changed"
        1 / 0
    """, then="print(rules.value())")
    return "failed to load: ZeroDivisionError" in out and "\nreal\n" in out, out


@case("functions that moved", "a unique name is found in its new module, and a missing one is reported")
def _moved(loader):
    code = """
        from modding import after
        @after("{}")
        def louder(result, *_args):
            return "changed"
    """
    _touched, moved = run_case(loader, code.format("data.old_rules.value"), then="print(rules.value())")
    _touched, method = run_case(loader, code.format("data.old_rules.Screen.name"), then="print(rules.Screen().name())")
    _touched, missing = run_case(loader, code.format("data.rules.gone"), then="print(rules.value())")
    ok = (moved.rstrip().endswith("changed") and method.rstrip().endswith("changed")
          and "cannot find data.rules.gone" in missing and missing.rstrip().endswith("real"))
    return ok, moved + method + missing


@case("code changed after export", "the mod still runs, and the Mods screen names the changed function")
def _changed(loader):
    code = """
        from modding import after
        @after("data.rules.value")
        def louder(result):
            return "changed"
    """
    _touched, out = run_case(loader, code, then="""
        mod_loader.record_targets("probe", "v1")
        print("SAME", mod_loader.describe_mod("probe")["changed_targets"])
        text = open("data/rules.py").read()
        open("data/rules.py", "w").write(text.replace("    return VALUE", "    # A comment.\\n    return VALUE"))
        print("COMMENT", mod_loader.describe_mod("probe")["changed_targets"])
        open("data/rules.py", "w").write(text.replace("return VALUE", "return VALUE + VALUE"))
        print("CODE", mod_loader.describe_mod("probe")["changed_targets"])
    """)
    return "SAME []" in out and "COMMENT []" in out and "CODE ['data.rules.value']" in out, out


@case("a start that fails", "the next start turns the active mods off and tells the player")
def _failed_start(loader):
    marker = {"mods/starting.json": '["probe"]'}
    then = """
        print("ACTIVE", mod_loader.is_mod_active("probe"), mod_loader.is_mod_enabled("probe"), len(modding.notices))
        import os
        print("MARKER", os.path.exists("mods/starting.json"))
        mod_loader.start_finished()
        print("MARKER", os.path.exists("mods/starting.json"))
    """
    _touched, failed = run_case(loader, "VALUE = 1", then=then, extra=marker)
    _touched, normal = run_case(loader, "VALUE = 1", then=then)
    return ("ACTIVE False False 1" in failed and "ACTIVE True True 0" in normal
            and "MARKER True\nMARKER False" in normal), failed + normal


class ModLoaderSecurityTests(unittest.TestCase):
    """Run each sandbox case in its own interpreter during normal discovery."""

    def test_sandbox_cases(self):
        for name, _detail, (ok, output) in run_cases(DEFAULT_LOADER):
            with self.subTest(case=name):
                self.assertTrue(ok, output)


def run_cases(loader):
    """Run each case with separate files and interpreters."""
    def check(item):
        name, detail, probe = item
        return name, detail, probe(loader)
    return run_process_probes(check, CASES)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--loader", default=DEFAULT_LOADER)
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    loader = os.path.abspath(args.loader)
    if not os.path.isfile(loader):
        print(f"no mod_loader at {loader}")
        return 2
    print(f"mod_loader under test: {loader}\n")

    failed = 0
    for name, detail, (ok, out) in run_cases(loader):
        print(f"[{'PASS' if ok else 'FAIL'}] {name} -- {detail}")
        if not ok:
            failed += 1
        if args.verbose or not ok:
            for line in out.strip().splitlines():
                print(f"       {line[:150]}")
    print(f"\n{len(CASES) - failed}/{len(CASES)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
