# How Updating Works

This file explains how a newer game opens data from an older Greater Diplomacy 5 (GD5) release.
"Migration" means this conversion.
This file is the primary guide. It has the full rules, the list of current conversion rules, and the procedure to add a rule.

For update checklists, see [the AI guide](update_ai.md) or [the human release guide](update_human.md).

Imports from Greater Diplomacy 4 (GD4) and Greater Diplomacy Hex Edition are not migrations.
Those are separate games. Their translation modules are in `map_logic/imports/`.

## The Goal

An older save must load and be playable in any later game.
Example: a v20 save opens in v40 and in every version after it.
Exact older values are less important. Statistics can change, and data that cannot convert can be dropped.

## Never Use Version Steps or a Chain

**Do not add version-numbered conversion steps. Do not make a chain of steps.**

A chain has one step for each release, such as `v47.py`, `v48.py`, and `v49.py`.
Each step converts data from the release before it. The version stamp selects the steps that run.
A save from many releases ago must then go through every step since its release.

This project does not use a chain, for these reasons:

- The project did not need one before. Older saves loaded because the loader converted older shapes when it found them.
- Each step expects the output of the step before it. One broken step stops every older save from loading.
- Each step uses the current game's helpers. A later change to a helper can break an old step without a change to the step.
  Shape-based rules also use current helpers, so the rules still need regression coverage.
- A chain grows with every release, and each release needs a new file and a new entry in a list.

Do not write per-version files. Do not add step lists such as `SAVE_STEPS` or `MOVE_STEPS`.

## Ownership

Keep all conversion of older GD5 data in the `data/migrations/` package. Its `__init__.py` lists each file.
Callers import names from the package: `from data import migrations`.

| File | Contents |
| --- | --- |
| `__init__.py` | The names that callers import. |
| `versions.py` | The version stamp, `upgrade_save`, and `upgrade_move`. |
| `conversions.py` | Every conversion rule for older saves and moves. |
| `validation.py` | Shared readers for known saved fields, including research containers. |
| `released_content.py` | Generated released names and historical equipment meanings used by runtime aliases and tests. |
| `research.py` | Research conversion by year, research level clamps, and the prerequisite grant. |
| `units.py` | Older unit names, categories, and metadata. |
| `settings.py` | Older settings names and mouse-button controls. |
| `repairs.py` | Load repairs for buildings, production orders, and faction rosters. |
| `tournament.py` | Older tournament projections and encrypted-file payloads, the decoded-size limit, and the SHA-256 key index of older files. |

Other modules own related data:

- Keep GD4 conversion rules in `map_logic/imports/gd4_translation.py`.
- Keep Greater Diplomacy Hex Edition conversion rules in `map_logic/imports/gdhex_translation.py`.
- Keep current settings fields, coercion, and serialization in `data/io/settings_schema.py`. Missing-setting defaults come from `data/json/starting_defaults.json`.
  The older `show_intro_popup` preference supplies both `show_strategic_intro_popup` and `show_tactical_intro_popup` when either current key is absent. Current mode-specific preferences take priority.
- Keep editable distribution preferences in `data/json/starting_defaults.json`.
- Keep current gameplay rules and validation in their shared rule modules.
- Keep saved-file access, compression formats, and storage synchronization in their input and output modules.
- The `armies.py`, `units.py`, `saves.py`, and `air.py` modules in `data/queries/` own unit identities, unit statistics, province overlays, air order repair, and spawned-territory repair.
- `map_logic/diplomacy/diplomacy_lifecycle.py` owns request, response, and treaty identities.
- `map_logic/diplomacy/faction_records.py` owns faction record validation.
- `map_logic/diplomacy/deal.py` reads old peace text, old trade fields, and AI prose as deals.

## How Conversion Works

`conversions.py` holds every conversion rule for older formats.
Every rule runs on every load, whatever version wrote the file.

Each rule finds an older shape in the data and converts it to the current format.
Examples:

- A province has `deployment_queue`. The rule moves its entries into `unit_queue` and `building_queue`.
- A production entry has `days_remaining`. The rule replaces it with `turns_remaining`.
- A unit has an older name, such as `Infantry Type 1917`. The rule changes it to the current stage name.

A rule must do nothing to current data.
Then it is safe to run on every load, on a save from any version.
The rules run in one fixed order. A rule that uses the result of another rule comes after it.

`migrations.upgrade_save` runs `convert_save` and stamps `GAME_VERSION`.
`convert_save` converts `meta.json` and `map_data.json`.

### One Rule Replaces Version Numbers

**Never reuse a saved field or identifier with a new meaning.**

A rule can only see the data. It cannot see which version wrote the data.
If a field keeps its name but changes its meaning, no rule can tell older data from current data.
Give the new meaning a new name. Or save the data that is necessary to read the older meaning.

`research_years` is an example.
Each save stores the stage years of the research tree that wrote it.
The loader compares these years with the active tree, so research converts without a version number.

`tactical_player_unit_id` is an optional reference to the controlled tactical division's existing `unit_id`.
The save builder and new history snapshots write the reference, or null outside tactical play.
After loading and repairing units, the loader binds tactical control to the matching live unit.
A selected history turn uses its own reference when recorded. Older saves and snapshots need no conversion:
an absent reference preserves the older country-control behavior. Tournament moves do not grant tactical control,
and real-time player projections omit the reference.

## Current Conversion Rules

These rules convert formats from released versions up to v46.
They also keep support for older save formats that v46 accepted.

- Country records lose the obsolete `allied_with` field. Factions and subjects do not change.
- Country records lose `ai_commitments` and `summit_log`, which AI summits wrote until summits were removed.
  Relation modifiers that those commitments added stay until they expire.
  Country conversion and research repairs skip the `FACTION_WAR_MAPS` bookkeeping record.
- Units, including aircraft cargo, lose the removed `morale` field.
- `deployment_queue` entries move into `unit_queue` and `building_queue`.
- Research projects without `points_remaining` receive points from their day countdown.
- Production entries with `days_remaining` receive `turns_remaining`. The day field has priority.
- Unnumbered recruitable units become level I in units, transports, queues, upgrade targets, custom production, and Spawn Unit actions.
- Older aircraft Trucks unpack on land or become Convoys at sea. Identity and health fraction do not change.
- Scripted events receive condition and action lists from their single fields.
- Inbox messages without `message_id` receive one.
- Release requests without `release_type` use Integrated.
- Older `ACCEPT_` and `REJECT_` entries move from `pending_diplomacy` to `diplo_responses`.
- Other `pending_diplomacy` entries stored as action text become delivered request records: `{"action": ..., "turns": 1, "timer": 0}`.
- Completed real-time saves without `offline_view` open as spectator replays.
- Scenario settings without a category's Use Defaults setting, such as `use_default_units`, keep using that category's saved values.
  `convert_scenario_settings` turns the setting off when the category has values, such as `unit_turn_overrides` or `unit_disabled`.
  Releases had no Use Defaults settings, so those values always applied. The rule runs on saves and on the player's `data/json/scenario_settings.json`.
- Older infantry, vehicle infantry, cavalry, militia, and artillery identifiers become named equipment stages.
- Unnumbered named equipment stages become level I, including vehicle infantry and heavy artillery.
- Units select the latest stage at or before their older equipment year.
- Transport names, aircraft cargo, production queues, upgrade targets, custom production lists, and scripted spawns use the same conversion.
- Map overlays, selected history snapshots, and [tournament intent moves](#tournament-moves) receive these conversions.
- Duplicate custom production entries combine when their older units become the same stage.
- Flags and portraits that releases through v48 stored as raw RGBA or RGB pixels become Base64 PNG text.
  `flag_data` and `portrait_data` keep their names because PNG text starts with the PNG signature, so the rule can tell the formats apart.
  The rule converts country records, Edit Flag and Edit Portrait actions, a selected history snapshot, and move appearances.
  The Historical Leaders library converts when it loads, as `scenario_settings.json` does. `"DEFAULT"`, empty text, and unreadable text do not change.

## What the Version Stamp Does

The game version is the save version.
`GAME_VERSION` in `data/constants.py` holds the version in development.
Set it to the new version when work on that version starts.
Then update the list of released names. See [Released Names](#released-names).

`version.txt` holds the last released version. Players download it to check for updates.
Only the owner changes `version.txt`, at release. Never change it during development.

Saves, tournament files, and move files record the version that wrote them:

| File | Field | Since |
| --- | --- | --- |
| Save (`meta.json`) | `version` | v15 |
| Tournament move | `game_version` | After v46 |

The stamp has three uses:

1. The game warns the player about a save, map, scenario, or tournament from a newer version, and still loads it.
   A screen that opens a save, map, or scenario asks first, with `ask_about_newer_version` in `screens/game/map_launch.py`.
   The tournament view shows a message after it opens. `load_warnings` in `data/map/load_map.py` compares the versions.
2. Real-time messages carry `game_version`. Every player must have the host's version.
   The host tells a guest with a different version why the connection closed.
3. A tournament host approves a move whose stamp differs from the host's version, or has no stamp.

The stamp never selects conversion rules.

## Three Kinds of Conversion

| Kind | When it runs | What it fixes | Examples |
| --- | --- | --- | --- |
| Conversion rule | On every load, before the libraries are selected | An older shape: a field that changed meaning, moved, or changed shape | `conversions.py` |
| Library conversion | On every load, after the scenario selects its libraries | Saved data that does not agree with the active unit and research libraries | `migrate_infantry_research`, `clamp_research_levels`, `grant_research_prerequisites`, `queries.refresh_unit_stats` |
| Load repair | On every load | Current data that is not valid | `clamp_building_level`, `clamp_saved_unit_levels`, `repair_faction_rosters` |

### Recovery and Input Validation

Getting an older save into a playable state takes priority over retaining every damaged value.
`validation.py` shares the readers used by conversion and research repairs.
For local saves and selected history, unreadable optional containers become empty containers.
Readable list entries, unknown extension fields, valid unit identities, paid orders, and their progress remain intact.
Numeric text is recovered when possible. Unreadable individual entries are dropped, invalid orders are canceled,
and missing production countdowns default to one remaining turn.
An order with no readable production target is dropped; conversion does not invent a refund for an unidentified order.
Repairs are logged and do not rewrite the original save files.

For example, `research_progress: null` becomes an empty mapping instead of preventing a load.
`current_research: null` and `default_research: null` remain valid empty states.
Local unit identity repair still replaces malformed or duplicate IDs.
Equipment levels and year lists retain the specific recovery rules below.
Unreadable world-file roots retain their existing errors.

Tournament commands are input from another player. Structural readers reject malformed submitted choices
before the host changes state; normal authentication, ownership, legality, session, turn, and duplicate checks remain mandatory.
A bad move produces a rejection and does not stop the importer from processing the next file.
Programming exceptions are not caught as input errors.
History remains lazy: research conversion repairs historical research fields, while ordinary snapshot fields convert only when selected.

### Library Conversions

A library conversion compares saved data with the active libraries.
A library edit changes its result. A library edit needs no new conversion rule.
A scenario can select different libraries. This conversion uses the libraries that the scenario selects.

- `migrate_infantry_research` compares saved research years with the active research tree.
  It converts every history snapshot too. See [History Snapshots](#history-snapshots).
- `clamp_research_levels` lowers a research level above the active maximum. The equipment tracks keep their levels.
  It removes queued projects, progress, and current research for a technology that the new maximum completes.
  This includes a saved level already equal to the active maximum.
- `grant_research_prerequisites` gives countries the prerequisite levels of technologies they already have.
  Older saves have technologies whose prerequisites were added later.
  Without them a country cannot research further levels of what it owns.
  The grant uses the active research tree for live countries and default research.
  It also covers a prerequisite between two levels of an equipment track. The equipment track keeps its level.
  Example: a country with a Modern Cavalry level receives Improved Cavalry Training.
- `queries.refresh_unit_stats` copies unit statistics from the active unit library.

`clamp_research_levels` and `grant_research_prerequisites` change only live state.
They run after a selected history turn becomes live state.

Unit statistics are an example.
Each load copies attack, defense, speed, and maximum health from the active unit library.
Unit training, Quality, and active policies of the unit's owner then change these values.
Health keeps its fraction of maximum health.
Example: a unit has 50 of 100 health. The library now gives 120 maximum health. The unit gets 60 health.

### Load Repairs

A load repair fixes data that the current rules do not allow. Load repairs are not migrations.
The clamps in `repairs.py` and `research.py` are load repairs. They share the package but are not conversion rules.
Example: a building level outside its family's range moves to the nearest level in the active library.

`clamp_saved_unit_levels` in `conversions.py` does this for numbered units.
It uses `clamp_unit_level` in `repairs.py` and visits the same unit names as the conversion rules.

- A unit level that is not in the active library moves to the nearest level of its family.
  Equal distances select the lower level. A name with no family in the library stays.
- It changes only live state, after a selected history turn becomes live state.
- `convert_move` applies the same clamp to tournament moves.
- An upgrade order that the clamp turns into an upgrade to the unit's own type is canceled.
- A tournament host can reject a move that upgrades a unit past the maximum level.
  The player must export the move again.

No load repair removes a unit whose type is not in the unit library.
A numbered unit with a family in the library gets a new level, as described above.
That unit stays, and it keeps its saved statistics. Only units of disabled families are removed.
Thus a conversion rule must give each released unit name a current name,
unless the level clamp gives it one.

## Research and Units by Year

The equipment tracks are infantry, cavalry, militia, and artillery.
Their stages have years. Conversion uses these years, not stage numbers.

### Research

Equipment research saves include `research_years` for the four tracks.
`data/queries/saves.py` copies these public year lists from the active research library when it builds a save.

On load, `migrate_infantry_research` does these steps for each track:

1. Find the year of the last completed stage in the saved `research_years`.
2. Count the stages in the active tree at or before that year.
3. Set that count as the new level.

Example with artificial years:
the active tree has stages for 1914 and 1918.
A country completed a 1917 stage in an older release.
The country now has the 1914 stage.
A country that completed a 1918 stage now has the 1918 stage.

History, default research, paused projects, and active project points keep their meaning.
Unfinished research points apply to the next stage.
A queued project is removed when its track is already complete.
An older unfinished first project receives its earlier equipment stages before that project continues.
An unresearched track without a pending project stays unresearched.
A save without `research_years` uses `LEGACY_INFANTRY_RESEARCH_YEARS` in `research.py`.

Tournament snapshots, older move projections, real-time snapshots, and imports use the same research-year representation.

### Units

A conversion rule changes older unit names to current stage names.
Example: `Infantry Type 1917` becomes the latest infantry stage at or before 1917.
`equipment_stage_aliases` in `units.py` makes this table from the default unit library.
Conversion runs before the scenario selects its libraries, so it cannot use the active library.

The rule converts units, transport cargo, production queues, upgrade targets, custom production lists, and scripted spawns.
Held volunteer units use the same conversion.
Conversion follows these known fields in saves, selected history, and moves. It leaves unknown fields and their contents intact.
When a new saved location holds a unit reference, include that location in the conversion.
The stat refresh then gives each unit its new statistics. Health keeps its fraction.

`released_content.EQUIPMENT` records each released equipment identifier's family, research track, and year.
`scripts/data/write_released_content.py` derives these descriptions from committed release libraries.
Explicit metadata supplies the meaning; libraries without metadata use the supported older naming rules.
`equipment_stage_aliases` compares these recorded years with the current default library.
Newly recorded equipment names therefore need no hand-written year ranges or aliases when the family still exists.
The original v46 family/date rules remain as a supplement for names that older loaders accepted even when no release library listed them.
Non-year renames and missing or renamed families still need explicit compatibility rules.
The generator refuses conflicting historical equipment meanings instead of guessing.

Some renames do not use years. Examples are `Piston Fighter` and `WW1 Tank`.
`LEGACY_UNIT_NAMES` in `units.py` lists them.

### Older Family Names in Unit Metadata

Unit metadata keeps the family names of older releases.
`data/generators/recipes.py` writes them from the prefix of each equipment line.
Example: `Trench Infantry I` has `family` `Infantry Type` and `settings_family` `Infantry`.

Two parts of the game read these names:

- `equipment_stage_aliases` finds the stages of an older family through `family`.
  Example: it finds the current stages for `Infantry Type 1917` in the `Infantry Type` family.
- Scenario settings use `settings_family` as their key. `get_base_item_name` reads it.
  The keys are in `unit_disabled`, `unit_turn_overrides`, and `unit_range_overrides`.
  Buildings use their family as the key in `building_disabled` and `building_turn_overrides`.

No conversion rule changes these settings keys.
Do not rename `family` or `settings_family` to match a player-facing name.
If a rename is necessary, add a conversion rule for the settings keys.
Also keep each older family in `equipment_stage_aliases`.
`ReleasedContentTests` fails when a released family no longer selects content.

## Opening an Older Save

`load_map_assets` in `data/map/load_map.py` does these steps:

1. `read_save_files` reads `meta.json`, `map_data.json`, and the turn history.
2. `upgrade_save` runs every conversion rule on `meta.json` and `map_data.json`, and stamps the current version.
   `upgrade_history_turn` converts the selected history turn, if there is one.
3. Scenario settings select the active libraries.
4. `migrate_infantry_research` converts research levels to the active research tree, in all history too.
5. A selected history turn replaces the current country and province state.
   `clamp_research_levels` then lowers levels above the active maximum.
   `grant_research_prerequisites` then gives countries the prerequisites of technologies they have.
   `clamp_saved_unit_levels` then lowers or moves unit levels that the active unit library does not have.
6. Country templates fill empty catalog records and missing fields.
7. Province repairs drop units of disabled families and buildings that the active library does not contain.
   A unit whose type is not in the library stays. See [Load Repairs](#load-repairs).
   A numbered building level outside its family range moves to the nearest level in the active library.
   Example: "Factory Lvl 50" becomes the highest Factory level. `migrations.clamp_building_level` does this.
   Queued building orders follow the same rule (`migrations.clamp_building_queue`). A paid order keeps its progress and refund.
   Gaps in the library's levels select the nearest existing level. Equal distances select the lower level.
   A building with no family in the library is still dropped.
8. `refresh_unit_stats` copies unit statistics from the active unit library. Health keeps its fraction of maximum health.
9. Faction roster repair removes members that cannot be in their faction.
   It occurs before faction pre-war maps are initialized.

Saves without a `factions` block convert their country faction fields through `repair_faction_rosters`.

### History Snapshots

The loader does not convert every history snapshot.
Only a selected history turn becomes live game state, so only that snapshot converts.
`migrations.upgrade_history_turn` converts that one snapshot when a player selects it.
The other snapshots stay in their saved format. The rules convert them if a player selects them later.
Do not convert every snapshot on load. On a large save with a long history, that adds several seconds to each load.

`migrate_infantry_research` is the exception. A save has one `research_years` list for all snapshots.
That function changes the list, so it must convert the levels in every snapshot at the same time.
If the list changed without the snapshots, their levels would be read against the wrong years.

### Broken Research Data

Equipment levels and year lists have specific recovery rules:

- An unreadable equipment level reads as the nearest whole level, or 0.
- A malformed year list cannot tell what its levels mean, so those levels stay as they are.
- A missing year list uses the original GD5 dates in `LEGACY_INFANTRY_RESEARCH_YEARS`.

Malformed local research objects and progress mappings become empty mappings.
Unreadable queued projects are dropped, while readable projects and paused progress are retained.
Research conversion and both research load repairs use the same recovery readers.

The loader does not write the save during conversion.
The next save writes the current format.
After the load, gameplay, user interface (UI), and AI code read only the current format.

## Older Identifiers and Fields

Settings accept `api_key` as `gemini_api_key` and `ollama_api_key` as `ollama_base_url`.
They accept `music_speed` and `sfx_speed` as `music_pitch` and `sfx_pitch`.
`LING` becomes `OPENROUTER`. `ling_api_key` and `ling_model` become `openrouter_api_key` and `openrouter_model`.
Writers use current names. Positional settings slots do not change.

Library loading converts `AEROSPACE` to `AIR` and `Aerospace` to `Air`.
Older unnumbered unit library keys convert to their canonical level-I identifiers.
Current keys take priority if a library contains both names. Unknown valid entry fields remain intact.
Research IDs stay unchanged in saves and multiplayer files.
Equipment unit IDs use stage names. Older IDs convert through the conversion rules.

## Scenario Information

`WorldState.scenario_metadata` owns optional Author and Description text.
The shared save builder writes `scenario_metadata` to `meta.json`, saves, and multiplayer snapshots.
The loader supplies empty text when an older file omits this optional field.
This additive field does not change an older field's meaning or require a conversion rule.
Scenario information remains the same when a selected history turn becomes live state.
Only local map editors can change it. Multiplayer commands cannot change it.

`WorldState.global_rules` owns the scenario's global rules.
The shared save builder writes `global_rules` to `meta.json`, saves, and multiplayer snapshots.
The loader supplies an empty list when an older file omits this optional field. It needs no conversion rule.
Each rule stores its type and strength as editor labels, such as `Make Peace With` and `Decent`.
Renaming a released label needs a conversion rule. `bypass_scripted_events` stores the Bypass Scripted Events? toggle.
Requests and answers that scripted events create carry an optional `scripted` field. Its absence means not scripted.

`WorldState.standalone_export_settings` owns the Standalone Export screen's choices: the standalone menu's
solid background color and the Base64 text of a PNG image that the menu draws over that color.
`image_fit` is `fill` (cover the screen and crop), `stretch`, or `actual` (the image's own size), and
`image_smoothing` chooses smooth or nearest-pixel scaling. Older settings use `fill` with smoothing.
`interesting_countries` lists the country selector's entries as `{"country", "rank", "description"}`,
where `rank` is `major` or `minor`. Saves keep the full country records that these entries name.
The shared save builder writes it to `meta.json` and saves. Real-time projections omit it.
`queries.normalized_standalone_export_settings` supplies the default color and an empty country list when an older file
omits the field or a value. It drops entries without a country ID or a known rank, and repeated countries.
This additive field needs no conversion rule. A selected history turn keeps the map's current settings.
A standalone export copies the settings into its `game.json`. An older `game.json` without them shows the default color.

The optional `music` object stores `album_name`, `starting_song` (an imported filename), `songs` (filename `name` and Base64 `data`), `icon` (Base64 PNG data), and `base_albums` (names from the shipped album list).
Imported files remain part of the scenario after their original files move or disappear. `data/io/standalone_music.py` owns normalization, import validation, size calculation, and export queues.
Missing music settings default to an empty album with no included songs, preserving older exports' behavior. This additive field needs no conversion rule.
The existing save builder and metadata loader preserve music in scenarios and saves; selected history keeps current export settings as before. Tournament player moves cannot edit export settings, and real-time projections continue to omit the whole field.
Export writes the selected media to `assets/music/<album>/`, includes synth assets for JSON songs, and sets the exported copy of `starting_defaults.json` before generating its preference files. The source preference defaults stay unchanged.

`SessionState.editor_scenario_name` is an editor draft. It is not saved in scenario data.
The loader derives the name from the selected folder.
`screens/editors/menus.py` owns save confirmation dialogs.
`data/map/save_map.py` validates folders and writes scenario files.

## Unit Event Report Compatibility

Each new damage entry can include `detail_parts` with text fragments and identified units' recorded owners.
Saves, tournament exports, and real-time snapshots retain these fragments.
`unit_events.normalize_log` validates the fragments and preserves the original details text.
Old reports without `detail_parts` keep plain text for other units until the next completed turn.
Their main unit still has its recorded owner's flag.
Existing Unknown unit entries cannot recover identities omitted by older recording rules.

## Unit Metadata

Unit libraries contain explicit identity and requirement metadata.
Queries read this metadata without parsing the unit identifier.
`legacy_unit_metadata` infers metadata from a name. It serves names that are not library entries and libraries without metadata.
Explicit metadata takes priority. Invalid explicit fields produce errors that identify the unit and field.
Unknown valid metadata fields remain intact.
`get_unit_unlock_requirement` retains its older three-field result as a compatibility adapter.
Runtime unlock checks use `get_unit_requirements` for explicit compound requirements.
Add new units in `data/generators/recipes.py`.

## Diplomatic Record Identities

Requests remain in each country's `pending_diplomacy` channel.
Responses remain in `diplo_responses`. They do not gain request travel counters.

Each new request receives `request_id` without consuming gameplay randomness.
Responses refer to the request they answer.
`normalize_diplomatic_records` gives requests without `request_id` reproducible identities from their content and country pair.
It runs on load, on save, and during turn processing.
Repeat normalization preserves identity, timing, escrow, and unknown fields.
An unmatched older response retains its explicit `legacy_unmatched` marker.
Current network input cannot use that marker to establish authority.

Ratification rounds use `treaty_id`. Member answers refer to their current round.
Older active rounds receive reproducible identities. Human waiting periods and immediate AI answers remain unchanged.
Saves, history, tournament files, and real-time snapshots retain these fields in their existing country-owned channels.
Private real-time channels remain filtered before transmission.

All tournament production queues use shared legality, cost, and aggregate budget checks.
Missing queue fields receive defaults from the shared constructor.
Existing paid entries retain progress. Explicit timing and refund differences retain host review.
Authentication, session checks, turn checks, and duplicate checks apply before host state changes.

Diplomacy commands validate supplied response references against host-owned requests.
The input adapter binds omitted references to matching current requests.
An omitted reference cannot identify a replaced request. Explicit stale references remain invalid.
A client-supplied identity never proves ownership or permission.

## Faction Records and Runtime Rules

`WorldState` owns the optional `factions` mapping. Stable faction IDs are its keys.
Each record contains name, leader, ordered members, and `pre_war_borders`.
Unknown valid record fields survive loading and disk saves.
Country faction fields and `FACTION_WAR_MAPS` are derived compatibility projections.
Valid canonical records take precedence over those projections.
Malformed record structures produce validation errors. Existing leader repair still selects missing successors after loading territory.
Older data without `factions` uses `faction_records.canonical_records` after the roster-repair pass.
Legacy identity conversion is reproducible. New identities do not consume gameplay randomness.
World saves, history, and multiplayer snapshots retain these identities.
Selected historical turns replace faction records together with country data.
Real-time recipient projection removes unknown private faction fields.

`scenario_settings` remains the saved rule source. Runtime libraries and indexes are reconstructed instead of serialized.
No-context library access reads defaults. Active gameplay passes its explicit world context.

## Tournament Moves

The current exporter writes `player_intents`, a list of choices such as unit orders or province queues.
The host rejects snapshot-format moves without `player_intents`, including files from v46 and earlier.
Players with a snapshot-format move must export again with the current game.

### Tournament File Authentication

Every player receives the tournament file, so the file must not show the keys.
The current exporter writes these fields:

| Field | Contents |
| --- | --- |
| `key_salt` | A public salt for the tournament. It comes from the session key, so it stays the same for all exports. |
| `verification_table` | The entries for the host, the spectator, and each player. Each index is a salted PBKDF2 value of the key. |
| `host_mac` | An HMAC over all other fields. Its key comes from the master key. Only the host can check it. |

Files from older releases have no `key_salt` and no `host_mac`.
For these files, `load_tournament` finds the entry with the older SHA-256 index from `migrations.legacy_key_index` and does not check a MAC.
The loader does not return the SHA-256 indexes for the export cache, so the next export indexes every key again.
A host must regenerate the shorter player keys of an older tournament. Use the key regeneration feature for this.

A current file with a missing or incorrect `host_mac` does not open for the host.
Players and spectators open the file without this check.

A current move file has no key hash. Its encrypted record holds `country_id`.
A move from an older release has a SHA-256 `hash`. The host compares it with the country's key before decryption.

Tournament files, move files, and decrypted records have size limits. The limits are in `data/multiplayer/tournament/files.py`.
`decode_saved_json` refuses decompressed data that exceeds the limit of the caller.

### How the Host Loads a Move

After authentication, `load_move_files` in `data/multiplayer/tournament/files.py` processes each move in this order.

1. Reads the stamp with `move_version` and rejects snapshot-format moves.
2. Requires host approval for a different or missing stamp, also from a newer version.
3. Runs `upgrade_move` on all intent moves, including moves with the host's stamp.
4. Checks the country, session, turn, and duplicate submissions. The encrypted `country_id` must agree with the file header.
   Older intent moves may omit the country, session, or turn fields.
5. Rejects faction-record replacement and verifies any compatibility projections with `tournament_player_intents`.
6. Validates the complete draft with the shared `PlayerActions` service and applies the choices only if validation succeeds.

### Move Conversion Rules

In `conversions.py`, `convert_move` normalizes older order and production identifiers, preferences, and appearance fields by shape.
It also applies the shared country, province, and unit conversions to compatibility projections carried by some older intent files.
Malformed known fields are rejected before the host applies the draft.

Compatibility projections are compared with the intents. Intent commands alone change host state.
Unchanged paid orders preserve progress and payment. Cancellation refunds are applied before the combined production and order costs are collected.

Tournament encryption, fog policy, and storage synchronization live in the tournament adapter.
The real-time adapter uses the same action service and owns identity checks, submission locks, and recipient filtering.

## Released Names

A release is a version that players received. Only released data needs conversion rules.
`version.txt` names the last release. Its Git history gives each release.

### Find a Release

1. Run `git log --format="%h %s" -- version.txt`.
   The newest commit with a stamp, such as `v46`, is that release.
2. Ignore test edits. They have stamps above the current release, such as `v999`, or stamps such as `v15a`.
3. Read a release file with `git show <commit>:data/json/unit_data.json`.
4. To get a full copy of a release, use `git archive <commit>` into a separate folder.
   Do not use `git checkout` or `git stash`. See `AGENTS.md`.

### The List of Released Names

`data/migrations/released_content.py` lists the names that releases wrote into saves.
It holds unit and building identifiers, scenario-settings family keys, and historical equipment descriptions.
Runtime aliases and tests import this generated inventory directly.
`scripts/data/write_released_content.py` writes the inventory from every release in the `version.txt` history.
An unreadable, empty, or malformed release library stops generation before the existing list is overwritten.
Generation requires full Git history. On a shallow clone, run `git fetch --unshallow` first.
The generator also refuses missing releases, changed recorded release commits, and removal of any previously listed name or family.
It also refuses removal or changed meanings of recorded equipment descriptions.
It keeps the existing inventory when a check fails.

`ReleasedContentTests` in `tests/test_data_migrations.py` checks each name:

- Released units and buildings pass through save conversion and resolve to current library entries.
  Buildings also pass through the normal province repair.
- Released settings families pass through save conversion and still select units or buildings.
  Disabled families and their production and range overrides keep the same family key and values.
- The release in `version.txt` is in the list.

A rename, a removed unit, or a lower level count can make this test fail.
Do not remove the name from the list. Add an alias or a conversion rule.

When `GAME_VERSION` changes to the next version, do these steps:

1. Make sure that the release commit is committed. The script reads only committed history.
2. Run `python scripts/data/write_released_content.py`.
3. Run `ReleasedContentTests`. Add aliases for names that fail.

## Adding a Conversion Rule

### Which Kind of Change Do I Need?

Use these rules when a change affects data from a released version:

- An additive field with a default that keeps old behavior needs no rule.
- Statistics and costs need no rule. Library conversions and the stat refresh adapt to them.
  Research levels and stage years adapt through the saved research years and library clamps.
  Reducing unit levels needs no rule while the family still exists. The level clamp handles it.
  Changing stage names or removing a family can remove released unit identifiers.
  Add conversions for those identifiers; unknown unit types retain their saved statistics.
  Building level reductions use the existing clamp only while their family still exists.
- A renamed unit, building, or setting needs an alias in this package.
  A renamed unit family or settings family also needs this. See [Older Family Names in Unit Metadata](#older-family-names-in-unit-metadata).
- A field that changes meaning, moves, or changes shape needs a conversion rule in `conversions.py`.
  Give the changed field a new name.
- Invalid data that the rules now prevent needs a load repair.

Never add a version-numbered step, a per-version file, or a list of steps.
Include only identifiers and formats that existed in supported released data.
To find out if a name was released, see [Released Names](#released-names).
Do not add rules for content introduced and changed only during development of the next release.
Keep existing rules. Remove a rule only when the user asks to drop support for that older format.

### Procedure

1. Give a changed meaning a new field or identifier name. Do not reuse the older name.
2. Add the rule to `data/migrations/conversions.py`. Put it after any rule whose result it uses.
3. Make the rule find the older shape and do nothing to current data.
4. Convert country records, province records, and `meta.json` fields.
   Make `convert_history_turn` apply the rule to a selected history snapshot too.
   If move files contain the changed data, make `convert_move` apply the rule too.
5. Change gameplay code to read only the new format. Remove any read-time adapter for the old format.
6. Preserve unknown valid fields and references held by other modules.
7. Add the rule to [Current Conversion Rules](#current-conversion-rules) in this guide.
8. Test older data, current data, and a save/load round trip.
9. Test affected multiplayer validation and player modes.
10. Run `tests/test_data_migrations.py`. It loads every built-in map and checks that current saves do not change.
    It also checks that every released name still converts.
11. Optional: run `scripts/maps/upgrade_shipped_maps.py` to write the built-in maps in the current format.

## Tests and Tools

- `tests/test_data_migrations.py` tests the conversion rules.
  It also loads every built-in map and checks that the rules do not change a current save.
  The map loads use the default scenario settings, not the local `data/json/scenario_settings.json`.
  `ReleasedContentTests` checks the names in `data/migrations/released_content.py`.
  The pull request workflow runs this module together with the equipment and tournament migration tests.
- `scripts/data/write_released_content.py` writes `data/migrations/released_content.py`. See [Released Names](#released-names).
- Write test fixtures as Python modules, not JSON files.
  `.gitignore` ignores `*.json` outside a few folders, so a JSON fixture in `tests/` is not committed.
- `tests/test_tournament_moves.py` tests move conversion and host review.
- `tests/test_tournament_archive.py` tests tournament file authentication and older tournament files.
- `tests/test_historical_infantry.py` tests the equipment tracks.
- Tests that replace `CURRENT_VERSION` replace it in `data.migrations.versions`.
- `scripts/maps/upgrade_shipped_maps.py` writes the built-in maps in the current format.
  This is optional. Built-in maps convert on every load.
