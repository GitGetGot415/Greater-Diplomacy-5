"""Pygame-rendered replacements for tkinter's messagebox.askyesno / simpledialog.askinteger.

Every function here is callback-based: instead of returning a value, it takes
an on_result callback and invokes it once the user answers. Two things drive
that shape (see ui/navigation/modal_stack.py for the full rationale):

- When a main-loop-managed display already exists (the normal in-game case),
  the dialog is pushed onto the modal stack and answered on a later frame --
  it can't block the caller, since blocking is exactly what freezes a pygbag
  browser tab (main.py's loop never gets to yield to the browser).
- When no display exists yet (standalone dev tools like
  scripts/maps/interactive_map_tester.py, run outside the game's main loop entirely),
  there's no modal stack pumping frames, so the dialog runs in its own window
  and short-lived blocking loop and calls on_result() right before returning --
  same callback shape, just resolved synchronously. Closing that window gives
  the dialog's cancel answer.

Both paths are ui/navigation/screen_runner.run_screen: every dialog is a
ModalScreen, like the larger tool windows. Call sites always look the same
either way: `ask_yes_no(title, msg, on_result=...)`.

Split by dialog kind: base.py (DialogScreen, the shared dialog shape, and
open_dialog), yes_no.py, choices.py (ask_choice), text_input.py (ask_integer/ask_string),
message_box.py (show_info/success/warning/error), help_window.py (show_navigation_intro),
person_info.py, comparison_table.py (show_comparison_table). Call sites
do `from ui import dialogs; dialogs.ask_yes_no(...)` or import a
name directly (`from ui.dialogs import show_person_info`), so every
public name is re-exported here at package level.
"""
from ui.dialogs.yes_no import ask_yes_no
from ui.dialogs.choices import Choice, ask_choice
from ui.dialogs.text_input import ask_integer, ask_multiline_string, ask_string
from ui.dialogs.message_box import (
    _KIND_ACCENTS,
    show_message,
    show_info,
    show_success,
    show_warning,
    show_error,
)
from ui.dialogs.help_window import show_navigation_intro
from ui.dialogs.person_info import show_person_info
from ui.dialogs.comparison_table import show_comparison_table
