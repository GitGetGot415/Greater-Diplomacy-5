"""The functions that Python mods use, and the machinery that runs them.

A mod's code imports this module:

    from modding import on, before, after, wrap, replace

    @on("turn_ended")
    def bonus(context): ...

    @after("data.queries.economy.calculate_all_economies")
    def richer(result, *args, **kwargs): ...

`on` answers a named event from EVENTS. The other four change one game function. The target is the function's
module path and name, such as "screens.menus.credits.Credits.refresh_ui". Write it as text in the decorator:
mod_loader reads the targets from the code before the game loads, so that it can prepare those functions.

Several mods can change the same function. A mod that raises an error is turned off, and the game continues with
its own function.

Keep this module free of game imports. mod_loader imports it before the game loads.
"""

import functools
import inspect
import json
import sys
import types
from typing import Callable, NamedTuple

#: The start of the module name of every mod's code. mod_loader names a mod's package after this prefix.
MOD_PACKAGE = "gd5_mods"

#: Every event a mod can answer with `on`, and what its function receives.
#: These names are a promise to mod authors. Do not rename or remove one.
EVENTS = {
    "game_started": "controller: the main menu is ready",
    "map_loaded": "map: a scenario or save finished loading",
    "game_saved": "map, folder: the game wrote a save or a scenario",
    "turn_started": "context: the turn begins, before AI countries plan",
    "combat_started": "context: orders are final, and movement and combat are next",
    "combat_ended": "context: movement and combat are complete",
    "economy_ended": "context: income, costs, and research are complete",
    "turn_ended": "context: every rule of the turn is complete, before the game records the turn's history",
    "screen_built": "screen: a screen made its buttons. Add your own to screen.elements",
}


class ModError(Exception):
    """A mistake in a mod, with a message for its author."""


class ModBlocked(PermissionError):
    """A Restricted mod tried an operation that it cannot use."""


class Patch(NamedTuple):
    mod: str
    kind: str
    function: Callable


#: {target: [Patch]} for every function that mod_loader prepared. A mod can change only these.
_patches = {}
#: {event: [Patch]}
_listeners = {name: [] for name in EVENTS}
#: {module name of a mod's code folder: mod ID}. mod_loader fills it.
mod_ids = {}
#: Messages for the player. The main loop shows them.
notices = []
#: mod_loader sets this. It receives a mod that raised an error, and turns it off for the next launch.
stop_mod = None


# ============================================================================ #
#                                FOR MOD CODE                                  #
# ============================================================================ #

def on(event):
    """Run the function when `event` happens. EVENTS lists what it receives."""
    check_event(event)
    return lambda function: _add(_listeners[event], "on", function)


def before(target):
    """Run the function before the target, with the target's arguments."""
    return _change(target, "before")


def after(target):
    """Run the function after the target, with its result and then its arguments.

    A returned value replaces the result. None keeps it.
    """
    return _change(target, "after")


def wrap(target):
    """Run the function in place of the target. Its first argument, `original`, calls the target."""
    return _change(target, "wrap")


def replace(target):
    """Run the function in place of the target, with the target's arguments."""
    return _change(target, "replace")


def _change(target, kind):
    patches = _patches.get(target)
    if patches is None:
        raise ModError(f"The game did not prepare {target!r}. Write the target as text directly in the decorator, "
                       "as in @after(\"data.queries.economy.calculate_all_economies\").")
    return lambda function: _add(patches, kind, function)


def _add(patches, kind, function):
    # Only a mod's own function keeps the mod's sandbox when the game calls it. A built-in would run without it.
    module = getattr(function, "__globals__", {}).get("__name__", "")
    mod = mod_ids.get(".".join(module.split(".")[:2]))
    if mod is None or not isinstance(function, types.FunctionType):
        raise ModError(f"@{kind} needs a function that your mod defines, not {function!r}.")
    patches.append(Patch(mod, kind, function))
    return function


def _calling_mod():
    """The ID of the mod whose code called a function of this module."""
    module = sys._getframe(2).f_globals.get("__name__", "")
    mod = mod_ids.get(".".join(module.split(".")[:2]))
    if mod is None:
        raise ModError("Only a mod's own code can call this function.")
    return mod


def saved_data(game):
    """This mod's own dictionary in a game. The game saves it, so put only JSON values in it.

    `game` is the map or context that an event or a patched function receives.
    """
    return game.world.mod_data.setdefault(_calling_mod(), {})


def add_button(screen, x, y, text, callback, *, width=200, color="blue"):
    """Add a button to a screen and return it. Use it in a "screen_built" event, because screens make their buttons again."""
    # The game's modules load after this one.
    import data.constants as c
    from ui.widgets.ui_elements import Button
    mod = _calling_mod()

    def press():
        try:
            callback()
        except Exception as error:
            # Mod boundary: mod code can raise anything, and the game continues without that mod.
            fail(mod, error)

    button = Button(x, y, (width, c.SIZES["medium"][1]), color, text, press)
    # Some screens keep a part of their elements when they refresh. Replace this mod's earlier button there.
    screen.elements = [element for element in screen.elements
                       if not (isinstance(element, Button) and element.text == text and element.rect == button.rect)]
    screen.elements.append(button)
    return button


def show_message(title, text):
    """Show a window with a message to the player."""
    # The game's modules load after this one.
    from ui import dialogs
    dialogs.show_info(title, text)


# ============================================================================ #
#                                FOR THE GAME                                  #
# ============================================================================ #

def check_event(event):
    if event not in EVENTS:
        raise ModError(f"There is no event named {event!r}. The events are: {', '.join(EVENTS)}.")


def saved_copies(mod_data):
    """The parts of {mod ID: data} that a save can hold. A mod that stored another type is turned off."""
    result = {}
    for mod, data in mod_data.items():
        try:
            result[mod] = json.loads(json.dumps(data, allow_nan=False))
        except (TypeError, ValueError, RecursionError) as error:
            fail(mod, ModError(f"saved_data must contain only JSON values: {error}"))
    return result


def announces_screen(refresh_ui):
    """Emit "screen_built" after a screen's outermost refresh_ui. ui/navigation/screen.py uses this for every screen,
    and also emits the event when it makes a screen."""
    @functools.wraps(refresh_ui)
    def build(screen, *args, **kwargs):
        if not _listeners["screen_built"] or screen._building_for_mods:
            return refresh_ui(screen, *args, **kwargs)
        screen._building_for_mods = True
        try:
            result = refresh_ui(screen, *args, **kwargs)
        finally:
            screen._building_for_mods = False
        emit("screen_built", screen)
        return result
    return build


def has_listeners(event):
    return bool(_listeners[event])


def emit(event, *args):
    """Tell every mod that answers `event`."""
    for patch in tuple(_listeners[event]):
        try:
            patch.function(*args)
        except Exception as error:
            # Mod boundary: mod code can raise anything, and the game continues without that mod.
            fail(patch.mod, error)


def prepare(target):
    """Let mods change this target. mod_loader calls this before it runs mod code."""
    _patches.setdefault(target, [])


def add_change(mod, kind, target, function):
    """Add a change that a mod does not make with Python. mod_loader uses it for JavaScript."""
    _patches[target].append(Patch(mod, kind, function))


def shim(target):
    """A decorator that runs the target's patches. It finds them when the function is called, not before."""
    patches = _patches.setdefault(target, [])

    def decorate(original):
        if inspect.iscoroutinefunction(original):
            async def patched(*args, **kwargs):
                if not patches:
                    return await original(*args, **kwargs)
                return await _run_async(tuple(patches), original, args, kwargs)
        else:
            def patched(*args, **kwargs):
                if not patches:
                    return original(*args, **kwargs)
                return _run(tuple(patches), original, args, kwargs)
        return functools.wraps(original)(patched)
    return decorate


def forget(mod):
    """Remove everything a mod registered."""
    for patches in (*_patches.values(), *_listeners.values()):
        patches[:] = [patch for patch in patches if patch.mod != mod]


def rename_mod(mod, name):
    """Give everything that a running mod registered its new ID. mod_loader calls this when the mod's folder gets a new name."""
    mod_ids.update({package: name for package, mod_id in mod_ids.items() if mod_id == mod})
    for patches in (*_patches.values(), *_listeners.values()):
        patches[:] = [patch._replace(mod=name) if patch.mod == mod else patch for patch in patches]


def fail(mod, error):
    """Stop a mod that raised an error, and tell the player."""
    forget(mod)
    stop_mod(mod, error)
    reason = str(error) if isinstance(error, ModBlocked) else f"{type(error).__name__}: {error}"
    notices.append(f"The mod \"{mod}\" caused an error, so the game turned it off.\n\n{reason}")


class _Original:
    """The function that a `wrap` patch receives. It remembers what happened, so a failed patch can be undone."""

    def __init__(self, function):
        self.function = function
        self.results = []
        self.error = None

    def __call__(self, *args, **kwargs):
        try:
            result = self.function(*args, **kwargs)
        except Exception as error:
            self.error = error
            raise
        self.results.append(result)
        return result

    async def call_async(self, *args, **kwargs):
        try:
            result = await self.function(*args, **kwargs)
        except Exception as error:
            self.error = error
            raise
        self.results.append(result)
        return result

    def is_game_error(self, error):
        """Whether the game's own function raised this error. The sandbox raises ModBlocked inside game code too."""
        return error is self.error and not isinstance(error, ModBlocked)


def _split(patches):
    """The patches that run before, in place of, and after the function."""
    return ([patch for patch in patches if patch.kind == "before"],
            [patch for patch in patches if patch.kind in ("wrap", "replace")],
            [patch for patch in patches if patch.kind == "after"])


def _run_before(patches, args, kwargs):
    for patch in patches:
        try:
            patch.function(*args, **kwargs)
        except Exception as error:
            # Mod boundary: see emit.
            fail(patch.mod, error)


def _run_after(patches, result, args, kwargs):
    for patch in patches:
        try:
            changed = patch.function(result, *args, **kwargs)
        except Exception as error:
            # Mod boundary: see emit.
            fail(patch.mod, error)
            continue
        if changed is not None:
            result = changed
    return result


def _wrapped(patch, inner):
    def call(*args, **kwargs):
        original = _Original(inner)
        try:
            if patch.kind == "replace":
                return patch.function(*args, **kwargs)
            return patch.function(original, *args, **kwargs)
        except Exception as error:
            # Mod boundary: see emit. An error of the game's own function is not the mod's fault.
            if original.is_game_error(error):
                raise
            fail(patch.mod, error)
        return original.results[-1] if original.results else inner(*args, **kwargs)
    return call


def _wrapped_async(patch, inner):
    async def call(*args, **kwargs):
        original = _Original(inner)
        try:
            result = (patch.function(*args, **kwargs) if patch.kind == "replace"
                      else patch.function(original.call_async, *args, **kwargs))
            return await result if inspect.isawaitable(result) else result
        except Exception as error:
            # Mod boundary: see emit.
            if original.is_game_error(error):
                raise
            fail(patch.mod, error)
        return original.results[-1] if original.results else await inner(*args, **kwargs)
    return call


def _run(patches, original, args, kwargs):
    first, around, last = _split(patches)
    _run_before(first, args, kwargs)
    call = original
    for patch in around:
        call = _wrapped(patch, call)
    return _run_after(last, call(*args, **kwargs), args, kwargs)


async def _run_async(patches, original, args, kwargs):
    first, around, last = _split(patches)
    _run_before(first, args, kwargs)
    call = original
    for patch in around:
        call = _wrapped_async(patch, call)
    return _run_after(last, await call(*args, **kwargs), args, kwargs)
