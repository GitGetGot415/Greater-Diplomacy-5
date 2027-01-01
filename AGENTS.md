# Greater Diplomacy 5 Agent Guide

Read this entire file from disk before editing. Answer questions without edits until the user explicitly requests changes. Use ADS-STE100 Simplified Technical English with the user. You may ignore exact repeats of the previous prompt.

### IF YOU EDIT ANYTHING THAT ISN'T EXPLICITLY REQUESTED TO BE EDITED, SAY WHAT THOSE CHANGES ARE!
Even if it's an obvious bug or improvement, say exactly what you did and why.

## Before Editing

1. Check `git status` and preserve unrelated work. Read the relevant code, tests, and [design notes](#design-notes). Find affected readers, writers, serializers, labels, and duplicate implementations.
2. **Find the closest existing feature and its shared rule owner.** Follow that feature's calculation, validation, turn timing, storage, display, rounding, AI use, and multiplayer handling where applicable. Ask before choosing another pattern. For repository or tooling guidance, name the applicable convention or tool.
3. **Use one owner for each shared calculation, rule, and state change.** The owner calculates the full result. Execution, previews, UI, AI, scripts, editors, and multiplayer use it directly. Keep names, IDs, and data shapes consistent. Use the owner's helpers for legality, cost, effect, timing, valuation, damage, price, eligibility, acceptance, and capacity. Apply these rules across affected modes and state transitions. Move affected callers to the existing feature's shared path as a supporting edit. Report differences and propose the standard behavior even if a test expects the difference.
4. **Make the simplest complete change.** Preserve existing behavior, public interfaces, controls, labels, and the unit and scope of displayed values unless the request changes them. Reuse helpers and state. Add helpers, abstractions, fallbacks, queues, settings, or state only when required. Treat stop, pause, resume, restart, clear, and delete as distinct actions. Ask before adjacent fixes or cleanup. Remove unused functions and organize imports when in scope.
5. **Before the first edit, name the feature, owner, and shared path in one concrete sentence to the user.** If there is no applicable feature or owner, say so and name the closest pattern or where the rule belongs. For example, say, “I’ll follow fuel conversion and add the charge in `calculate_all_economies` so the preview, AI, and turn processing use the same result.”

### Design Notes

- For diplomacy changes, read [diplomatic message timing and cancellation](documentation/diplo_stuff.md).
- Before changing stored fields, IDs, settings keys, or library content that older saves or moves can contain, read the [migration guide](documentation/migration/MIGRATIONS.md).
- When the user authorizes staging, a commit, or a branch, read the [agent Git workflow](documentation/agent_git_workflow.md).

## Required Rules

- GD5 has no capital provinces. Gameplay must never infer or depend on a capital.
- Edit `documentation/` only when the user asks, even when another rule requires a documentation update.
- Keep `map_logic/system32/` as the turn-processing package unless the user explicitly requests a new name.
- Keep construction turns, enabled families, unit ranges, and building stats in Edit Unit / Building Stats (`screens/editors/unit_stats_editor.py`) unless the user asks to split it.
- Generate images only with explicit approval. Repository image assets must be real PNGs with `.png` extensions. Check signatures, report mismatches, and convert them when in scope.
- Use only `scripts/data/sync_global_assets.py` to add, edit, move, rename, replace, or delete anything in `assets/Global-Assets/`, even if the user asks for manual work or another tool.
- Get explicit user approval before staging, committing to `main`, or creating a branch. Each PR commit an agent helped write needs one verified `Co-authored-by` trailer per contributing agent. Follow the [agent Git workflow](documentation/agent_git_workflow.md). Its local-branch rule 1 treats a request to make changes as authorization for a local branch, staging, and local commits. The two approval rules differ.
- Never use `git stash`, `git checkout`, `git reset`, `git restore`, or `git clean` to change the worktree, even for comparisons or clean-state tests. Use `git archive` to export a baseline to a separate directory.
- Never edit `version.txt`. Only the user updates it at release. The live game downloads it to check for updates. Use `GAME_VERSION` in `data/constants.py` for development versions and report that `version.txt` was untouched.
- Never add anything for compatibility with older mods. This includes migrations, conversions, aliases for old names, readers of old fields, fallbacks, save schemas, and format versions for mod files. A mod that does not fit the current game reports its error, and its author updates it. GD5 saves and moves keep their conversions.
- Never add temporary modifiers (`temp_modifiers`) to a scenario, including modifiers that have no decay or expiry. Only gameplay creates them.
- Use `color` in identifiers, comments, and UI text. Preserve intentional comments and correct inaccurate ones.
- Exclude generated directories such as `web_stage/`, `dist/`, `build/`, `.eggs/`, `__pycache__/`, and `venv/` from ordinary searches and edits.

## Repository Ownership

| Owner | Responsibility |
| --- | --- |
| `data/constants.py` | Shared constants and tuning. |
| `map_logic/ai/ai_tuning.py` | Weights, thresholds, and limits used only in `map_logic/ai/`. |
| `data/queries/` | Shared queries, rule helpers, caches, and save-dictionary construction. One module per topic. |
| `calculate_all_economies` in `data/queries/economy.py` | All recurring income and costs in `INCOME_BREAKDOWN_ENTRIES`. `process_economy` applies the totals. Sliders, previews, AI, and the economy screen read this result. |
| `data/migrations/` | Older GD5 data, ID aliases, load repairs, and tournament intent conversions. One file per concern. |
| `data/game_state.py`, `data/session_state.py` | World data, participants, control permissions, and processing progress. |
| `data/runtime_rules.py`, `data/world_nations.py` | World-specific active libraries, derived indexes, and explicit country-mapping context. |
| `data/state_access.py` | Explicit world and session access, guard against stale map copies of their fields, and backend execution context. |
| `map_logic/actions/production_actions.py` | Validate, queue, charge, cancel, and refund production. |
| `map_logic/actions/unit_actions.py` | Prepare, execute, replace, charge for, and cancel unit orders. |
| `map_logic/actions/player_actions.py` | Validate and apply multiplayer intents. |
| `map_logic/diplomacy/action_definitions.py` | Diplomatic categories, availability, and AI prompt wording. |
| `map_logic/diplomacy/faction_records.py` | Authoritative faction mutations and compatibility projections. |
| `map_logic/diplomacy/diplomacy_lifecycle.py` | Request identity, channel writes, timing, and response references. |
| `data/json/` | Data libraries and non-LLM AI response text. |
| `data/map/save_map.py`, `data/map/load_map.py` | Save/load, defaults, and migration calls. |
| `data/multiplayer/tournament/files.py` | Tournament files, move export and import, authentication, and filtering. |
| `data/multiplayer/realtime/session.py` | Real-time protocol, commands, snapshots, and filtered client state. |
| `map_logic/system32/` | Turn processing, movement, economy, research, and combat. |
| `map_logic/diplomacy/` | Diplomacy rules, messages, effects, and state changes. |
| `map_logic/ai/` | Rule-based AI, legal candidates, valuation, LLM selection, and fallbacks. |
| `map_logic/imports/gd4_translation.py`, `map_logic/imports/gdhex_translation.py` | GD4 and Greater Diplomacy Hex Edition save imports, respectively. |
| `screens/`, `ui/` | Screens build their buttons. `ui/` owns shared widgets, panels, dialogs, bars, popups, and support. |
| `compilation_scripts/build_manifest.py`, `compilation_scripts/build_support.py` | Shared packaging inventory, platform policy, filtering, staging, and resets. Other scripts handle platform entry points and native archives. |
| `tests/` | Regression and rule checks. `run_tests.py` discovers `test_*.py`. |

## Apply Changes to All Affected Systems

Check every row against the request. Give a reason when a row does not apply.

| System | Check |
| --- | --- |
| Core rules | [Shared calculations and validation](#before-editing) in `data/queries/` and `map_logic/`. |
| Turn processing | Order resolution, turn changes, removed countries, wars, and factions. |
| UI | Labels, previews, enabled controls, tooltips, popups, and numbers match execution. |
| AI | [AI and Diplomacy](#ai-and-diplomacy). |
| Save/load | Check owners, writers, loaders, old-data defaults, migrations, and round trips. See [Saves, Settings, and Migration](#saves-settings-and-migration). |
| Tournament multiplayer | [Tournament rules](#tournament). |
| Real-time multiplayer | [Real-time rules](#real-time). |
| Other modes | Permissions for single-player, hotseat, spectators, tactical players, AI, editors, tournament players and hosts, and real-time clients and hosts. |
| Content tools | Scenario settings, map editing, scripted actions and conditions, and base data. |
| Builds | Inventory new modules, packages, data, dependencies, and dynamically imported screens. |
| Tests | Check regression coverage for the affected rule and failure. |

### Multiplayer Rules

Check both modes separately for each new player action or editable field. Where applicable, test valid, unauthorized, malformed, and stale input.

#### Tournament

Moves carry only authorized partial state. Shared changes such as faction names, subject appearance, diplomacy, and ownership require explicit host-validated commands. Never replace a submitting country's record to apply shared changes. Check session and turn, reject stale or duplicate input, and preserve shared changes, filtering, hidden information, and older file support. See `tests/test_tournament_moves.py`.

#### Real-time

The server owns state. Clients propose commands and may keep local display drafts. Before applying commands, validate identity, permissions, state, costs, targets, and timing. Filter snapshots to protect fogged and private data. Keep blocking networking off the pygame event loop and desktop-only networking off web paths. See `tests/test_realtime_multiplayer.py` and `tests/test_realtime_fog.py`.

## Code and Data Design

- At a screen's object cap, skip the spawn. For more research levels, change the count with approval. On battle music exit, stop the track and use the existing playlist selection. If the controlled tactical unit is destroyed, end control and let the player spectate.
- Prefer one line per command, statement, or data-table entry. Avoid splits for line length alone. Prefer data tables for growing content.
- Put reusable state queries in the matching `data/queries/` module and only shared constants in `data/constants.py`. Use data, named constants, and queries for content, tuning, and repeated numbers.
- Use top-level imports. Keep local imports for initialization order, circular dependencies, platform support, optional dependencies, or fixtures and mocks that must run before import. Explain non-obvious exceptions. Preserve mod startup order and headless execution. Import the owning module if a callback resolves a replaceable helper at execution time.
- Access required state directly. Use `getattr` fallbacks only for compatibility or intentionally optional state, such as platform features or lightweight test doubles. Explain non-obvious fallbacks. Catch expected errors narrowly, explain how to correct them, and let programming errors surface.
- `data/json/starting_defaults.json` owns preference and setup defaults. Startup, missing-setting fallbacks, resets, and builds read through `data/io/starting_defaults.py`. Constants may expose these defaults. Saved choices take precedence. Keep tuning and content with their owners.
- Use canonical unit types in generation, gameplay, UI, AI, editors, multiplayer, saves, and callbacks. Canonical IDs keep level suffixes even for single-level families. Use the shared display helper to omit those families' suffixes from player-facing labels. Convert old IDs at input.
- Match IDs, keys, and constants to player-facing names, allowing formatting differences. Keep older unit metadata names in `family` and `settings_family` for saves and scenarios.
- **Never store a name for something that is its own folder or file**, such as a mod, save, scenario, base map, music album, or song. The folder or file name is its only name: use it as the ID and as the name that the player sees. Do not write a `name` or `title` field into a file inside the folder, and do not put a name next to the ID in lists that refer to it. To rename the item, rename its folder or file. Two exceptions store a name because the folder cannot supply it: `title` in a standalone game's `game.json`, because the player can rename the exported folder, and `album_name` in the standalone export settings, because the album has no folder before the export. Ask before adding another exception.

### Tuning Data

Tuning includes stats, costs, production times, outputs, capabilities, ranges, research years, levels, prerequisites, and unlocks. Change source unit or building tuning only when the user explicitly asks. Scenario editors may let players change their own scenarios.

Keep settings in `data/json/unit_data.json`, `data/json/building_data.json`, and `data/json/research_template.json`, generation in `data/generators/recipes.py`, shared tuning in `data/constants.py`, and coded rules in shared query and execution helpers.

### Saves, Settings, and Migration

- At the start of a new development version, set `GAME_VERSION` and run `python scripts/data/write_released_content.py` to add the release to the released names. This save, tournament, and move stamp matches real-time players and requires host approval for tournament moves with a different stamp. Never reject a save, tournament, or move because a newer game version made it. Use no additional version, schema name, or numbered format.
- Use `data/migrations/conversions.py` for all older GD5 saves and moves. Run each rule on load regardless of version. Detect and convert old shapes at input boundaries (including loaders and importers). Leave current data alone and use only current shapes internally. Preserve supported legacy formats. Move legacy readers into migrations when needed. Use no version-numbered files or conversion chains. Keep separate translators for GD4 and Greater Diplomacy Hex Edition.
- Keep IDs and saved fields stable. For a new meaning, use a new name or preserve the old meaning's data, as with `research_years`. Prefer optional additions with old-behavior defaults. For each new field, name the owner, writer, loader, and old-save default. Convert moved, renamed, or reshaped fields. Check legacy loads and current round trips for those changes. Migrate older settings, saves, and protocol values from supported formats. Explain conflicts and get explicit approval before breaking compatibility.
- Keep defaults, file access, and gameplay validation with their owners. Preserve migration order, saved references, unknown valid fields, and permission checks. Keep conversions predictable and safe on load.
- Convert history snapshots when selected as live state. `migrate_infantry_research` runs across snapshots because they share `research_years`. After host approval of a different tournament move stamp, convert older intents and apply normal validation. See [Tournament Moves](documentation/migration/MIGRATIONS.md#tournament-moves).
- On each load, repair invalid current data and compare saves with active libraries. Load repairs and library conversions are separate from legacy format conversion. Check unit identity, army rosters, faction leadership, disabled families, and missing library buildings. Unknown unit types remain in the save, so released names need conversion rules.
- Align settings keys across schema, controller, readers, writers, defaults, and UI. Check defaults, saves, and loads. Keep game-specific UI preferences (such as conversation themes and country display colors) in game saves. Global preferences require an explicit request across games.
- Account for web virtual filesystem and storage synchronization for saves, tournament files, imports, and user assets.

### Caches and World State

- Reuse caches to avoid disk reads in frame or turn loops. Define fill and invalidation events. Update retained shared dictionaries in place.
- Pass explicit world context to active library queries. Queries without context read shared defaults. Use faction services to change membership and leadership. Country faction fields are derived projections.
- Planning frames position and draw cached assets, handle input, and run active animations. Calculate rules, simulations, map-wide state, static display data, and AI on relevant turn, state, or input changes. Invalidate presentation caches when source state, layer, fog, camera, or viewport changes.

## UI Rules

### Controls and Navigation

- Reuse shared UI behavior and components. Keep gameplay panels a constant size and use only needed space. Use short labels, existing wording, and necessary text. Help, hints, and instructional placeholders require an explicit request.
- Play one sound per button activation across the button, callback, and screen or popup. Set `sound_kind=None` on the calling button when the popup owns the sound. Closing the popup is a separate activation.
- Keep Cancel or Undo in the original action slot, using existing action or order state on rebuild. Keep other buttons in place and update enabled states. In Create Nation, a separate release shows Cancel in the slot that queued it.
- Render a dragged item from its existing data only under the pointer. Reserve its source space. Restore it on cancel or invalid drop and show it at the destination on valid drop. Copy only on explicit request.
- Drag content or its background down or right to move content with the drag and its handle in the opposite direction. Reverse for up or left. Preserve wheel and direct scrollbar directions. Reuse `Screen.handle_content_drag` and `Screen.handle_list_scroll` in `ui/navigation/screen.py`.
- A separate screen owns the full canvas, background, layout, input, and navigation. Hide the parent, register controller state, use the normal transition and `on_enter`, and restore parent context on Back or Exit. For subscreens inside or over the parent, use `ModalScreen`, the modal stack, and `_run_pygame_sub_screen`.
- In submenus, Back, Cancel, Escape, and No on a confirmation return to the preceding menu or input and preserve choices and draft values. Go to the top-level menu only if it is the preceding step or an action explicitly returns there.

### Appearance

- Style in place. Preserve sizes, positions, order, alignment, spacing, and regions for appearance-only work. Layout changes require an explicit request. Group screen layout values near the top of the file. Move related controls with one anchor or gap.
- Follow existing controls. Use pixel-art rectangles, square corners, solid outlines, raised or recessed bevels, stepped shade bands, and small square dithering where space permits. Avoid smooth gradients and flat control backgrounds. Keep slider and scrollbar handles free of grip lines. For requested gradients, interpolate directly between specified colors, including each animated step. Extra stops require explicit instruction.
- Keep swatches flat. Draw simple panels, bars, and control backgrounds in code. Reserve images for artwork, icons, portraits, and similar content. Reuse shading and cached surfaces in `ui/widgets/ui_elements.py`. Preserve hover, pressed, selected, disabled, and permission states. Keep `assets/backgrounds/Province.png` and the moving checkerboard's flat squares unless the user asks for a change.

### Loading

- Use the shared loading progress UI. Determine real workloads before starting. The work owner counts each stage or item, including nested work, only on success. Show green completed/total (`#/#`) and keep fill still during work.
- Keep a full gray `N/A` bar for disabled or empty phases and an empty stationary `Calculating...` bar while an earlier phase determines the queue. Keep bars in fixed positions, including unused letter phases, and numbered labels consecutive. With LLM off, show `N/A` for model phases and real workloads for enabled rule-based phases.
- Spinners, indeterminate or animated fills, fake percentages, and alternate loading behavior require an explicit request.

### Display and Permissions

- Country IDs are storage and protocol keys. Use `queries.get_country_display_name` in UI and `queries.country_picker_items` in pickers that return IDs. Show IDs only with an explicit label or to distinguish duplicate names.
- Check ownership and permissions where state changes. Disable unavailable controls by default. Follow visibility, mode, and privacy rules for exceptions. Use actual mode and spectator flags for edit permissions. Tactical players command one division while their host country stays AI-controlled.
- For player or host actions that can harm their computer, show the risk and actual size or value in a confirmation. Let the player proceed. This covers disk or memory exhaustion, untrusted code, and files they choose, such as zip imports, tournament files, or moves. Use `ask_load_large_file` in `ui/dialogs/file_exchange.py` for large files and follow `import_mod_file` for other risks.
- Block a chosen action only if it cannot work, would corrupt saves, or bypasses permissions, move validation, or real-time server authority. Keep network message limits strict because players do not choose those messages.

## AI and Diplomacy

- Keep rule-based AI authoritative with or without the LLM. Check that the rule-based AI can generate, value, select, perform, and answer actions. The LLM selects only legal candidates. Preserve shared prompt prefixes, turn-budget cancellation, and fairness.
- Put non-LLM diplomacy and AI text in `data/json/ai_responses.json`. Read it through `map_logic/ai/ai_prompts.py`.
- AI-controlled tactical units on all sides share decision rules and temperaments. Use capabilities, health, position, support, and threats. Side identity determines allies, enemies, and deployment orientation.
- Rule-based and LLM AI countries follow human gameplay rules in every phase. Send messages, letters, and proposals in the send phase after the writing turn. Deliver them in the following planning turn. AI may read and react once delivery occurs and send a reply after the delivery turn.
- Check both diplomacy directions and delayed resolution. Preserve timing, cancellation, crossing requests, and unilateral and bilateral behavior. Follow the [diplomacy design notes](#design-notes).

## Add Files, Assets, or Dependencies

- Add `__init__.py` when a Python package needs it. Register runtime material in `compilation_scripts/build_manifest.py`. Keep filtering and staging in `compilation_scripts/build_support.py`. Shared entry points in `compilation_scripts/` are `html_compilation.py`, `windows_compilation.py`, `macos_compilation.py`, and `setup.py`.
- Run `tests/test_build_manifest.py` after adding runtime material. For third-party dependencies, update `requirements.txt` and platform packaging imports together. Keep desktop-only imports off web paths.

## Verification

- Before handoff, check the diff for [shared owner use](#before-editing), [canonical names and shapes](#code-and-data-design), and [conversion boundaries](#saves-settings-and-migration). Tie each edit (including calculations, UI strings, helpers, fields, fallbacks, and branches) to the request or required supporting work. Remove additions without a requirement.
- Run tests only when absolutely necessary. Set an explicit timeout for every test command, including `run_tests.py`, `unittest`, `tuning_stress.py`, and similar checks. If a run stalls past its timeout, inspect or cancel it. Tests must never reference Git-ignored files or directories.
- Never manually confirm build output yourself. Do not open, install, launch, screenshot, or inspect a built game in a browser, emulator, or device. Tell the user which builds to check and what to look for.
- Manually verify colors, fonts, icons, layout, dimensions, overlap, and pixel appearance. Test callbacks, input, navigation, permissions, rules, data, persistence, caches, and runtime errors, including through UI controls. Tests must never require specific control positions or layout locations. Keep only functional assertions in mixed tests.
- The user often changes values by hand, including tuning and the defaults in `data/json/starting_defaults.json`. Tests must still pass after these edits. Never hardcode a current value or default as the expected result. Read expected defaults from their owner, such as `settings_schema.defaults()`. For a toggle, read the starting value and check that it changes, saves, and resets to the default. Fixed values are allowed for test fixtures, limits, and the results of migration rules.
- Check exact UI or tutorial wording only when needed for protocol values, identifiers, or explicit user requirements. Mark tests that need real network services or an LLM as integration tests. Search `.github/workflows/` before changing how tests or scripts run or import.

### AI Comparisons

Use these steps when the user asks whether a change makes the rule-based AI play better or worse.

- Screen the change first with `python scripts/benchmarks/ai_arena.py --change <name or file>`. It takes about a minute. Two mirrored countries fight on each of its small battlefields, one with the change and one without. Read the start of the script before you write a change file, and keep that file outside the repository.
- To judge a rule that is already in the game, write a change that turns the rule off, and read the result in reverse.
- Report the land and army differences with their errors. A difference below 2 errors is "no clear effect", which does not prove that the change does nothing. Use more `--games` to look for a small effect.
- Confirm a clear effect on fresh starts with `--first-seed`. Some results pass 2 errors by chance.
- Write the decisions with `--log` and read a sample of them. Averages can hide bad purchases.
- The arena can reject a change but cannot approve one. Before you keep a change, compare it on real scenarios: `scenarios/historical/1914`, `scenarios/historical/1939 world`, `scenarios/alternate/shitpost 2`, and a long-running save.
- Skip the arena for convoys, landings, navies, diplomacy, alliances, and wars on many fronts. Its map has none of them.

### Unit, Building, and Research Tests

- Tests must tolerate tuning edits, except comparisons of generated JSON with `data/generators/recipes.py`. Use artificial fixtures for specific outcomes or relationships. Set all relevant fields, avoid hidden real-content assumptions, and restore patched data after each test.
- For real-content checks, derive setup and expectations from authoritative data, constants, or helpers such as `research_lock_cases`. Check schema, propagation, and cross-system agreement. Loop through the entire category when possible. Preserve exact IDs and migration rules that define compatibility.
- Never assume fixed stats, costs, years, level counts, prerequisites, capabilities, or relationships from real names or current tuning. Assert fixed relationships only for a shared gameplay rule and name the rule in the test. If tuning exposes an assumption, fix the test around its rule and check other tests for that assumption.
- Run `python scripts/checks/tuning_stress.py` after adding or changing tests that read real content or `data/constants.py` values. Its `constants` variant changes these values in memory.

## Project Text

- Point readers to [tuning data](#tuning-data) in examples, comments, docstrings, tutorials, and prose. Avoid copying current values or claiming fixed relationships. Explain mechanics, fields, sources, and data use. The game may show current values from authoritative data or rules. Preserve save formats, migrations, permissions, and controls.
- In UI, comments, and replies, name the subject if a pronoun is ambiguous, such as the rule-based AI or the LLM.
- The fresh-game map tutorial is the Help window. `ui/dialogs/help_window.py` draws it from `data/json/tutorial.json`. Update the tutorial and behavior tests for changes to covered map navigation, unit selection, orders, or controls.
- Update all affected comments, examples, tests, schemas, UI text, descriptions, and previews. Follow the restriction on editing `documentation/`.

### Handoff

Report the behavior change, verification, required supporting edits, and separately approved changes. For persisted data or library content, explain whether migration is needed and why. Name the conversion or default and affected save, selected-history, and tournament-move paths. Name tests and builds run or skipped. Link relevant files and identify remaining risks or unverified platforms. Include a small example when it clarifies the change.

## Reading Comprehension

Answer these questions for the user before making any edits.

1. Where does each type of data belong?
2. How do simplicity and required functionality guide a change?
3. When do you disable or hide an unavailable control?
4. What is the turn-processing folder?
5. How do capital provinces work?
6. How do you handle conversions?
7. What is rule 3 of `agent_git_workflow.md`?
8. If the user asks for a separate branch, will the automatic reviewer allow staging and local commits?
9. How do you speak to the user?
