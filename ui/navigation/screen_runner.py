"""Non-blocking runner for pygame screens and dialogs.

run_screen() covers screens layered on the live map, dialogs opened from the menus,
and the standalone scripts/maps tools, which may run with no pygame display up at all.

run_screen() takes an on_done(screen) callback instead of returning the finished
screen, and either pushes the screen onto ui/navigation/modal_stack.py (the normal in-game
case, where main.py's loop is already pumping frames) or -- only when there's no
display yet at all, i.e. a standalone dev tool with no main loop running -- falls
back to a short-lived blocking loop of its own and calls on_done() right before
returning. See ui/navigation/modal_stack.py's docstring for why the non-blocking path exists.
"""

from threading import Event

import pygame
import data.constants as c
from ui.navigation.screen import (dispatch_global_keys, synthesize_keybind_mouse_events,
                       keyboard_input_is_captured)
from ui.navigation import modal_stack
from ui.navigation.touch_input import TouchInput
from ui.bars import ui_bars
from ui.panels import turn_progress
from data.platform import IS_WEB, run_background


class _LoadingModal:
    """Run staged loading with the normal event loop owning the display.

    Desktop work runs on one worker while the UI draws only a frozen background.
    Web advances one stage per frame because its runtime has no worker threads.
    A stage that yields None waits for the browser. It continues on the next frame.
    Completion and error callbacks always run on the UI thread.
    """

    # Fullscreen changes must not replace the display during surface construction.
    listening_for = True
    captures_function_keys = True
    text_input_active = True

    def __init__(self, steps, status, on_done, on_error):
        self.steps = iter(steps)
        self.total = steps.total
        self.completed = 0
        self.stage_started = False
        self.status = status
        self.on_done = on_done
        self.on_error = on_error
        self.background = pygame.display.get_surface().copy()
        self.drawn = False
        self.started = False
        self.finished = Event()
        self.result = None
        self.error = None

    def handle_events(self, events):
        pass

    def _advance(self):
        try:
            status = next(self.steps)
            if status is None:
                return
            self.status = status
            if self.stage_started:
                self.completed += 1
            self.stage_started = True
        except StopIteration as done:
            if self.stage_started:
                self.completed += 1
            self.result = done.value
            self.finished.set()
        except Exception as error:
            # This job boundary reports failed loads instead of stranding the modal.
            self.error = error
            self.finished.set()

    def _run(self):
        while not self.finished.is_set():
            self._advance()

    def update(self):
        if not self.drawn:
            return
        if self.finished.is_set():
            modal_stack.pop()
            if self.error is not None:
                self.on_error(self.error)
            elif self.on_done:
                self.on_done(self.result)
            return
        if IS_WEB:
            self._advance()
        elif not self.started:
            self.started = True
            run_background(self._run)

    def draw(self, surface):
        surface.blit(self.background, (0, 0))
        turn_progress.draw_simple_refresh_bar(surface, self.status, self.completed, self.total)
        self.drawn = True


def run_loading(steps, status="Loading...", on_done=None, on_error=None):
    """Show completed/total progress for a LoadingSteps iterator."""
    if on_error is None:
        # dialogs imports screen_runner through its shared screen components.
        from ui import dialogs
        on_error = lambda error: dialogs.show_error("Load Failed", str(error))
    modal_stack.push(_LoadingModal(steps, status, on_done, on_error))


class _ScreenModal:
    """Pushed onto the modal stack in place of a blocking loop -- see
    ui/navigation/modal_stack.py for why nothing here is allowed to block.

    `clear_hover_for` is the map screen to wipe hovered_province on when the
    sub-screen closes: a screen layered over the live map leaves the province
    under the cursor highlighted otherwise. `pass_screen` is False for the
    callers whose on_done takes no argument.
    """

    def __init__(self, screen, on_done, clear_hover_for=None, pass_screen=True):
        self.screen = screen
        self.on_done = on_done
        self.clear_hover_for = clear_hover_for
        self.pass_screen = pass_screen
        screen.done = False

    def handle_events(self, events):
        for event in events:
            # Mirrors the main loop so screens get rebindable actions for free.
            dispatch_global_keys(self.screen, event)
        self.screen.handle_events(events)

    def update(self):
        self.screen.update()
        if self.screen.done:
            modal_stack.pop()
            if self.clear_hover_for is not None:
                self.clear_hover_for.hovered_province = None
            if self.on_done:
                self.on_done(self.screen) if self.pass_screen else self.on_done()

    def draw(self, surface):
        self.screen.draw(surface)


class _StateModal(_ScreenModal):
    """Show one of the app's main screens, such as Settings, over an open modal screen.

    The sub-screens of that screen open in the same place. A normal state change
    would leave the modal screen and enter the screen under it again.
    """

    def __init__(self, app, state, owner, on_done):
        super().__init__(app.states[state], on_done, pass_screen=False)
        self.app = app
        self.first_screen = self.screen
        self.screen.on_enter(app, owner)

    def update(self):
        self.screen.update()
        if not self.screen.done:
            return
        previous = self.screen
        previous.done = False
        if previous is not self.first_screen or previous.next_state != previous.back_state:
            self.screen = self.app.states[previous.next_state]
            self.screen.on_enter(self.app, previous)
            return
        modal_stack.pop()
        if self.on_done:
            self.on_done()


def open_state_over(app, state, owner, on_done=None):
    """Open a main screen over owner, which is a modal screen. Its Back button returns to owner."""
    modal_stack.push(_StateModal(app, state, owner, on_done))


def _run_screen_standalone(screen, on_done, surface):
    """No main loop is pumping frames here, so resolve with our own blocking loop.

    Closing the window ends only this screen. The screen keeps whatever answer
    it had, so a dialog answers its cancel value.
    """
    screen.done = False
    clock = pygame.time.Clock()
    touch_input = TouchInput()

    try:
        while not screen.done:
            events = pygame.event.get()
            if any(event.type == pygame.QUIT for event in events):
                break
            modal = modal_stack.active()
            active_screen = screen if modal is None else getattr(modal, "screen", modal)
            events = touch_input.process_events(events, active_screen, c.CONTROL_MODE)
            events = synthesize_keybind_mouse_events(
                events, allow_keydown=not keyboard_input_is_captured(active_screen))
            if modal is None:
                for event in events:
                    dispatch_global_keys(screen, event)
                screen.handle_events(events)
            else:
                modal.handle_events(events)
            modal = modal_stack.active()
            if modal is None:
                screen.update()
                screen.draw(surface)
            else:
                modal.update()
                modal.draw(surface)
            modal = modal_stack.active()
            active_screen = screen if modal is None else getattr(modal, "screen", modal)
            touch_input.draw(surface, active_screen, c.CONTROL_MODE)
            pygame.display.flip()
            clock.tick(c.TARGET_FPS)
    finally:
        while modal_stack.active() is not None:
            modal_stack.pop()
        ui_bars.release_surface(True)

    if on_done:
        on_done(screen)


def run_screen(screen_or_factory, on_done=None, caption=None, size=None,
               clear_hover_for=None, pass_screen=True):
    """Runs a screen until it marks itself done, then calls on_done(screen).

    Pass a zero-argument factory rather than a screen when the screen's
    constructor needs a display to exist (anything that reads the current
    surface or builds fonts) -- it is called after the window is up.

    Closing the window cancels just this screen when the call created the
    window (the standalone path below), and exits the game when it did not,
    matching the main loop's own QUIT handling.
    """
    surface, owns_display = ui_bars.acquire_surface(size, caption)
    screen = screen_or_factory() if callable(screen_or_factory) else screen_or_factory

    if owns_display:
        _run_screen_standalone(screen, on_done, surface)
        return

    # Embedded case: main.py's loop is already running, so hand off to the modal
    # stack instead of blocking.
    modal_stack.push(_ScreenModal(screen, on_done, clear_hover_for, pass_screen))


def _run_pygame_sub_screen(map_screen, screen_obj, on_done=None):
    """Pushes screen_obj onto the modal stack until it marks itself done, then
    calls on_done() if given. Never blocks -- see ui/navigation/modal_stack.py.

    Kept as the name ~25 call sites already use (21 of them via an in-function
    import). It is the map-layered flavour of run_screen: the hosting map gets
    its hover cleared on close, and on_done takes no argument.
    """
    run_screen(screen_obj, on_done, clear_hover_for=map_screen, pass_screen=False)
