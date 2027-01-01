## Greater Diplomacy 5

Greater Diplomacy 5 is an open source grand strategy game which has a timeline that spans 1800 - 2200

what makes it unique is that ai controlled countries can be made to use an llm to process diplomacy, making interactions with them very immersive

feel free to look around, fork it, clone it, etc

## Maintaining Raw Source
if you want to run the raw source from here, this section covers how to get it and keep it updated. don't use Code > Download ZIP for this, since a zip can't be updated with git.

**Pros:** you get every update as they are uploaded rather than getting full versions every now and then on itch.io.

**Cons:** its harder to setup (requiring git and python 3.11 or newer installed), although i've tried to make it as simple as it can be for you in this guide.

first, install git from https://git-scm.com/install/. the installer has a lot of options just click "next" through them, they aren't necessary.
*(p.s dont choose to download any of the extra apps & gui, just the base.)*

second, open a terminal in the folder where you want the game to be and run `git clone https://github.com/GitGetGot415/Greater-Diplomacy-5.git`. this downloads gd5 into a new folder named `Greater-Diplomacy-5`.

third, go into that folder with `cd Greater-Diplomacy-5` and run `pip install -r requirements.txt` to install all dependencies.

fourth, run `python main.py` to start the game.

whenever you want to check if there's an update, run `git pull` in that folder. if it says "Already up to date.", you are at the latest version. If not it will
automatically upd everything to latest version on github.

## Updating Shared Assets

GD5 includes its copy of the shared assets in `assets/Global-Assets/`. The file `assets/Global-Assets.commit` records the source commit.

Keep a local [Global-Assets](https://github.com/GitGetGot415/Global-Assets) checkout next to GD5. From the GD5 folder, run `python scripts/data/sync_global_assets.py` to pull updates into that checkout and import its current commit. Pass a commit or tag to import a local revision without pulling. Use `--repo` if the shared checkout is in a different folder. Review the asset changes and commit them with the updated revision file.

## For MacOS Users
When installing Greater Diplomacy 5, and double clicking "main" artifact that is extracted from packaged on itch.io zip it might display this popup

"“main” is damaged and can’t be opened. You should move it to the Bin." with no option to start anyways.

The fix:

For every installation of Greater Diplomacy 5, this command needs to be ran:
xattr -dr com.apple.quarantine /path/to/the/GD5/main.app

## Real Time Multiplayer

desktop real-time multiplayer hosts use TLS. Source and packaging environments need the `cryptography` Python package (`pip install cryptography`); the Windows and macOS build recipes bundle it automatically. Browser builds intentionally show real-time multiplayer as desktop-only.
## Running Tests

Run `python run_tests.py` for the full suite. It uses up to eight worker processes.
Use `--jobs 4` to use fewer processes, or `--jobs 1` for a sequential run.
Use `python run_tests.py tests.test_tournament_moves` to run one module.

The runner stores measured durations in the ignored local `.test_durations.json` file.
Later runs use these timings to balance work. Missing or invalid timing data does not prevent a run.
Ordinary modules stay together to preserve their fixtures and discovery hooks.
Independent map and song cases can run on separate workers.

## Benchmarking with Objective Judge Horizon

[Objective Judge Horizon](https://github.com/Pr1nted/objective-judge-horizon) compares turn-based strategy games on the same machine. `scripts/benchmarks/ojh_benchmark.py` lets it measure Greater Diplomacy 5 through the game's own code rather than an outside driver:

```bash
python scripts/benchmarks/ojh_benchmark.py turns --turns 250 --scenario scenarios/historical/1939
python scripts/benchmarks/ojh_benchmark.py fps --seconds 5 --late-turns 20 --scenario scenarios/historical/1939
```

`turns` plays every nation as AI with no window and times each whole turn through `turn_manager` (AI preparation, resolution and the map refresh passes). `fps` opens the real window with no frame cap and times the menu, the map (start, zoomed out, zoomed in, scrolling, late game), the research screen and the map while a turn resolves. Model-driven diplomacy is skipped, as with Force Skip. Results are printed as `OJH ...` lines on stdout; the tool's docstring lists them.
