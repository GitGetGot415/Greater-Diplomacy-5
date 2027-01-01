"""Check release inventory against sources and inspect actual staging behavior."""
import ast
import contextlib
import importlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from compilation_scripts import build_manifest as manifest, build_support as support, setup as mac_setup
from data.io import game_files, starting_defaults

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "compilation_scripts")
INTENTIONALLY_UNSTAGED_FILES = set(manifest.DEV_ONLY_FILES)
NON_PACKAGE_DIRS = {
    ".git", ".github", ".eggs", "__pycache__", "venv", ".venv", "build", "dist",
    "web_stage", "assets", "base_maps", "saves", "scenarios", "tournament_saves",
    "compilation_scripts", "context", "scripts", "mods", "tests",
    # Standalone game exports hold copies of the game source.
    "exports",
}
DEV_ONLY_PACKAGES = set(manifest.DEV_ONLY_PACKAGES)

def _sub_screen_opener_module_paths(tree):
    """Module-path string literals passed to every _sub_screen_opener() call."""
    paths = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "_sub_screen_opener" and len(node.args) > 1):
            try:
                paths.append(ast.literal_eval(node.args[1]))
            except (ValueError, SyntaxError):
                pass
    return paths


def startup_imports(tree):
    """Yield (line, top-level module name) for each import that runs when the module loads."""
    pending = [tree]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.Import):
            yield from ((node.lineno, alias.name.split(".")[0]) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level:
            yield node.lineno, node.module.split(".")[0]
        elif not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            pending.extend(ast.iter_child_nodes(node))


def top_level_modules():
    return {f for f in os.listdir(ROOT)
            if f.endswith(".py") and os.path.isfile(os.path.join(ROOT, f))
            and f not in INTENTIONALLY_UNSTAGED_FILES}


def first_party_packages():
    """Dotted names of every package (a directory with __init__.py) that ships."""
    found = set()
    for dirpath, dirnames, filenames in os.walk(ROOT):
        rel = os.path.relpath(dirpath, ROOT).replace(os.sep, "/")
        if rel == ".":
            dirnames[:] = [d for d in dirnames if d not in NON_PACKAGE_DIRS]
            continue
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        if "__init__.py" in filenames:
            found.add(rel.replace("/", "."))
    return found


class BuildManifestTests(unittest.TestCase):
    def test_repository_inventory_is_complete(self):
        self.assertFalse(top_level_modules() - set(manifest.DESKTOP_SOURCE_FILES))
        self.assertFalse(top_level_modules() - set(manifest.WEB_SOURCE_FILES) - {"soloud.py"})
        packages = first_party_packages()
        self.assertFalse(packages - set(manifest.RUNTIME_PACKAGES) - DEV_ONLY_PACKAGES)
        self.assertFalse({p.split(".")[0] for p in packages} - set(manifest.SOURCE_PACKAGES))

    def test_web_startup_needs_no_module_that_the_browser_runtime_omits(self):
        sample = ast.parse("import wave\ntry:\n    from wave import open\nexcept ImportError:\n    pass\ndef later():\n    import wave\n")
        self.assertEqual(sorted(startup_imports(sample)), [(1, "wave"), (3, "wave")])
        supplied = {Path(name).stem for name in manifest.WEB_STDLIB_FILES}
        self.assertLessEqual(supplied, manifest.WEB_MISSING_STDLIB)
        paths = [Path(ROOT, name) for name in manifest.WEB_SOURCE_FILES if name.endswith(".py")]
        paths += [Path(ROOT, manifest.WEB_STDLIB_DIR, name) for name in manifest.WEB_STDLIB_FILES]
        for package in manifest.SOURCE_PACKAGES:
            paths += [path for path, _ in game_files.package_files(ROOT, package) if path.suffix == ".py"]
        found = [f"{path.relative_to(ROOT).as_posix()}:{line} imports {module}" for path in paths
                 for line, module in startup_imports(ast.parse(path.read_text(encoding="utf-8-sig")))
                 if module in manifest.WEB_MISSING_STDLIB - supplied]
        self.assertEqual(found, [], "The web and Android games cannot start with these imports")

    def test_dynamic_screens_have_explicit_hidden_imports(self):
        tree = ast.parse(Path(ROOT, "screens/game/map_buttons.py").read_text(encoding="utf-8"))
        needed = set(_sub_screen_opener_module_paths(tree))
        self.assertTrue(needed)
        for args in (manifest.windows_arguments(), manifest.windows7_arguments()):
            hidden = {args[i + 1] for i, arg in enumerate(args[:-1]) if arg == "--hidden-import"}
            self.assertFalse(needed - hidden)
        for module in needed:
            self.assertTrue(Path(ROOT, module.replace(".", "/") + ".py").is_file())
        self.assertFalse(needed - set(manifest.MAC_INCLUDES))

    def test_platform_native_dependencies(self):
        args = manifest.windows_arguments()
        for package in ("dragoman", "cryptography", "quickjs", "py_mini_racer"):
            self.assertEqual(args[args.index(package) - 1], "--collect-all")
            self.assertIn(package, manifest.NATIVE_PACKAGES)
        win7_args = manifest.windows7_arguments()
        self.assertEqual(win7_args[win7_args.index("--distpath") + 1], manifest.WINDOWS7_DIST_DIR)
        self.assertEqual(win7_args[win7_args.index("quickjs") - 1], "--collect-all")
        excluded = {win7_args[i + 1] for i, arg in enumerate(win7_args[:-1]) if arg == "--exclude-module"}
        self.assertEqual(excluded, set(manifest.WINDOWS7_EXCLUDED_MODULES))
        self.assertEqual(set(manifest.DESKTOP_SOURCE_FILES) - set(manifest.WEB_SOURCE_FILES), {"soloud.py"})
        self.assertIn("libdragoman.so", manifest.WEB_SOURCE_FILES)
        self.assertIn("soloud", manifest.MAC_INCLUDES)
        # Desktop HTTPS requests verify servers with certifi's cacert.pem.
        self.assertIn("certifi", mac_setup.OPTIONS["packages"])

    def test_dev_only_packages_really_are_unimported(self):
        importers = []
        for dirpath, dirnames, filenames in os.walk(ROOT):
            dirnames[:] = [d for d in dirnames if d not in NON_PACKAGE_DIRS]
            for filename in filenames:
                if not filename.endswith(".py"):
                    continue
                path = Path(dirpath, filename)
                module = str(path.relative_to(ROOT)).replace(os.sep, ".")[:-3]
                if any(module.startswith(pkg) for pkg in DEV_ONLY_PACKAGES):
                    continue
                source = path.read_text(encoding="utf-8")
                for pkg in DEV_ONLY_PACKAGES:
                    if f"import {pkg}" in source or f"from {pkg}" in source:
                        importers.append(f"{module} imports {pkg}")
        self.assertEqual(importers, [])

    def test_build_entry_points_are_import_safe(self):
        original = os.getcwd()
        for module in ("html_compilation", "windows_compilation", "windows7_compilation", "macos_compilation",
                       "setup", "android_tools", "android_compilation", "test_android_build", "multi_compilation",
                       "build_github"):
            with patch("subprocess.run", side_effect=AssertionError("process during import")):
                importlib.import_module("compilation_scripts." + module)
            self.assertEqual(os.getcwd(), original)

    def test_py2app_setup_runs_from_project_root(self):
        result = subprocess.run([sys.executable, os.path.join(SCRIPTS, "setup.py"), "--name"],
                                cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_asset_inventory_batches_git_rules_and_refreshes_each_scan(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
            (root / ".gitignore").write_text("*.tmp\n/assets/fallback.json\n", encoding="utf-8")
            assets = root / "assets"
            nested = assets / "nested"
            nested.mkdir(parents=True)
            (nested / ".gitignore").write_text("!keep.tmp\n", encoding="utf-8")
            for relative in ("ignored.tmp", "nested/keep.tmp", "visible space é.txt", "fallback.mp3", "full.mp3"):
                (assets / relative).write_text("fixture", encoding="utf-8")
            for name in ("fallback.json", "full.json"):
                (assets / name).write_text(json.dumps({"format": "BeepBox", "channels": []}), encoding="utf-8")
            for platform in ("web", "windows", "windows7", "macos"):
                with self.subTest(platform=platform), patch.object(
                        support.subprocess, "run", wraps=subprocess.run) as run:
                    inventory = {relative.as_posix() for _, relative in support.distributed_files(root, platform)}
                self.assertEqual(run.call_count, 1)
                self.assertIn("--stdin", run.call_args.args[0])
                self.assertIn("-z", run.call_args.args[0])
                self.assertIn("assets/nested/keep.tmp", inventory)
                self.assertIn("assets/visible space é.txt", inventory)
                self.assertIn("assets/full.json", inventory)
                self.assertNotIn("assets/ignored.tmp", inventory)
                self.assertNotIn("assets/fallback.json", inventory)
                self.assertEqual("assets/full.mp3" in inventory, platform == "windows7")
                self.assertEqual("assets/fallback.mp3" in inventory, platform in ("web", "windows7"))
            (root / ".gitignore").write_text("", encoding="utf-8")
            inventory = {relative.as_posix() for _, relative in support.distributed_files(root, "web")}
            self.assertIn("assets/ignored.tmp", inventory)
            self.assertIn("assets/fallback.json", inventory)
            self.assertNotIn("assets/fallback.mp3", inventory)

    def test_git_inventory_preserves_missing_git_and_non_repository_behavior(self):
        path = Path(ROOT, "assets/fixture.txt")
        for failure in (FileNotFoundError("git is unavailable"),
                        subprocess.CompletedProcess([], 128, stdout=b"", stderr=b"not a repository")):
            options = {"side_effect": failure} if isinstance(failure, OSError) else {"return_value": failure}
            with self.subTest(failure=failure), patch.object(support.subprocess, "run", **options):
                self.assertEqual(support.git_ignored_paths(ROOT, [path]), set())
        with patch.object(support.subprocess, "run") as run:
            self.assertEqual(support.git_ignored_paths(ROOT, []), set())
            run.assert_not_called()

    def test_staged_sources_saves_settings_and_scratch(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary, "source").resolve()
            for relative in set(manifest.DESKTOP_SOURCE_FILES + manifest.WEB_SOURCE_FILES + ("mac64-libsoloud.dylib",)):
                target = source / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("fixture")
            for name in manifest.WEB_STDLIB_FILES:
                target = source / manifest.WEB_STDLIB_DIR / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("fixture")
            files = {
                "data/json/settings_config.json": '{"private": true}',
                "data/json/shuffle_disabled_tracks.json": '["local"]',
                "data/json/research_display.json": '{"defaults": {"icon_scale": 3}}',
                "data/research_display.py": "pass",
                "data/runtime.py": "pass", "data/__pycache__/runtime.pyc": "private",
                "scripts/editors/tool.py": "pass", "data/generators/tool.py": "pass",
                "screens/game/runtime.py": "pass", "ui/rendering/widget.py": "pass",
                "data/multiplayer/realtime/relay_service.py": "pass",
                "map_logic/action.py": "pass", "saves/local/save.json": "private",
                "tournament_saves/local.json": "private", "mods/local.py": "private",
                "scenarios/map_editor/scratch.json": "private",
                "scenarios/historical/map.json": "{}", "base_maps/map.json": "{}",
            }
            defaults = starting_defaults.read_starting_defaults()
            defaults["active_albums.json"] = ["Fixture Album"]
            defaults["starting_song.json"] = {"track": "assets/music/Fixture Album/start.ogg"}
            defaults["scenario_settings.json"] = {"fog_of_war": False}
            files[manifest.STARTING_DEFAULTS_PATH] = json.dumps(defaults)
            for relative, content in files.items():
                target = source / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content)
            image = source / game_files.LOCAL_ASSETS_DIR / "image.png"
            image.parent.mkdir(parents=True)
            image.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
            shared_files = {}
            for folder in game_files.GLOBAL_ASSET_FOLDERS:
                relative = Path(folder, "shared.png")
                shared_image = source / game_files.GLOBAL_ASSETS_DIR / relative
                shared_image.parent.mkdir(parents=True)
                shared_files[relative] = b"\x89PNG\r\n\x1a\n" + folder.encode()
                shared_image.write_bytes(shared_files[relative])
            for platform in ("web", "windows", "windows7", "macos", "linux"):
                destination = Path(temporary, platform)
                with patch.object(support, "git_ignored_paths", return_value=set()):
                    support.stage_release(source, destination, platform)
                for directory in manifest.EMPTY_DIRS:
                    self.assertEqual(list((destination / directory).iterdir()), [])
                for name in manifest.WEB_STDLIB_FILES:
                    # A desktop copy would replace Python's own module.
                    self.assertEqual((destination / name).is_file(), platform == "web")
                self.assertFalse((destination / "scenarios/map_editor/scratch.json").exists())
                self.assertTrue((destination / "scenarios/historical/map.json").exists())
                self.assertFalse((destination / "data/__pycache__/runtime.pyc").exists())
                self.assertFalse((destination / "scripts/editors/tool.py").exists())
                self.assertFalse((destination / game_files.GLOBAL_ASSETS_DIR).exists())
                self.assertFalse((destination / game_files.LOCAL_ASSETS_DIR).exists())
                self.assertEqual((destination / "assets/image.png").read_bytes(), image.read_bytes())
                for relative, contents in shared_files.items():
                    self.assertEqual((destination / "assets" / relative).read_bytes(), contents)
                for name in starting_defaults.PREFERENCE_FILES:
                    self.assertEqual(json.loads((destination / "data/json" / name).read_text()), defaults[name])
                for name in ("random_setup", "ai_defaults"):
                    self.assertFalse((destination / "data/json" / name).exists())
                self.assertEqual(json.loads((destination / manifest.STARTING_DEFAULTS_PATH).read_text()), defaults)
                self.assertEqual(json.loads((destination / "data/json/research_display.json").read_text()),
                                 {"defaults": {"icon_scale": 3}})
                for name in ("data/runtime.py", "screens/game/runtime.py", "ui/rendering/widget.py",
                             "data/multiplayer/realtime/relay_service.py", "map_logic/action.py",
                             "data/research_display.py"):
                    self.assertTrue((destination / name).is_file())
                self.assertEqual(support.png_signature_mismatches(destination), [])
                (destination / "assets/image.png").write_bytes(b"wrong format")
                self.assertEqual(support.png_signature_mismatches(destination), [str(destination / "assets/image.png")])
                if platform == "macos":
                    with patch.object(support, "git_ignored_paths", return_value=set()):
                        mac_files = {Path(f).relative_to(source) for _, files in support.mac_data_files(source) for f in files}
                    self.assertIn(Path("data/runtime.py"), mac_files)
                    self.assertNotIn(Path("saves/local/save.json"), mac_files)

    def test_audio_filter_preserves_platform_difference(self):
        audio = Path(ROOT, "assets/local.mp3")
        with patch("beepbox_audio.has_beepbox_replacement", return_value=True):
            with patch.object(support, "is_git_ignored", side_effect=lambda p: str(p).endswith(".json")):
                self.assertTrue(support.include_asset(audio, "web"))
                self.assertTrue(support.include_asset(audio, "windows7"))
                self.assertFalse(support.include_asset(audio, "windows"))
                self.assertFalse(support.include_asset(audio, "macos"))
            with patch.object(support, "is_git_ignored", return_value=False):
                self.assertFalse(support.include_asset(audio, "web"))
                self.assertTrue(support.include_asset(audio, "windows7"))

    def test_cleanup_paths_are_contained(self):
        with self.assertRaises(ValueError):
            support.verified_build_path(ROOT, "..")
        with self.assertRaises(ValueError):
            support.verified_build_path(ROOT, ".")
        self.assertEqual(support.verified_build_path(ROOT, "dist"), str(Path(ROOT, "dist").resolve()))

    def test_windows_build_preserves_other_platform_outputs_and_removes_the_spec_file(self):
        # Import the entry point only for this integration of cleanup, compiler, and ZIP staging.
        from compilation_scripts import windows_compilation

        original_directory = os.getcwd()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            # Use temporary fixture paths, never the checkout's distribution directories.
            output = root / "packages/windows"
            output.mkdir(parents=True)
            (output / "obsolete.dat").write_bytes(b"old Windows output")
            android = root / "packages/android/game.apk"
            android.parent.mkdir()
            android.write_bytes(b"keep Android output")
            unrelated = root / "packages/other.dat"
            unrelated.write_bytes(b"keep other output")
            source = root / "runtime.py"
            source.write_text("# fixture\n", encoding="utf-8")

            def compile_fixture(command):
                destination = root / command[command.index("--distpath") + 1]
                destination.mkdir(parents=True, exist_ok=True)
                (destination / "main.exe").write_bytes(b"compiled Windows executable")
                (root / "main.spec").write_text("# generated\n", encoding="utf-8")
                return subprocess.CompletedProcess(command, 0)

            try:
                with patch.object(windows_compilation, "REPO_ROOT", str(root)), \
                        patch.object(manifest, "WINDOWS_DIST_DIR", "packages/windows"), \
                        patch.object(windows_compilation.subprocess, "run", side_effect=compile_fixture), \
                        patch.object(windows_compilation, "distributed_files", return_value=[
                            (source, Path("runtime.py"))]), \
                        patch.object(windows_compilation, "reset_runtime_files"):
                    windows_compilation.main()
                self.assertEqual(android.read_bytes(), b"keep Android output")
                self.assertEqual(unrelated.read_bytes(), b"keep other output")
                self.assertFalse((root / "main.spec").exists())
                self.assertFalse((output / "obsolete.dat").exists())
                self.assertEqual((output / "main.exe").read_bytes(), b"compiled Windows executable")
                archives = list(output.glob("*.zip"))
                self.assertEqual(len(archives), 1)
                with zipfile.ZipFile(archives[0]) as archive:
                    self.assertEqual(set(archive.namelist()), {"main.exe", "runtime.py"})
                    self.assertEqual(archive.read("main.exe"), b"compiled Windows executable")
            finally:
                os.chdir(original_directory)

    def test_macos_build_preserves_other_platform_outputs_and_caches(self):
        # Exercise the entry point with a temporary compiler/ditto fixture, not macOS tools.
        from compilation_scripts import macos_compilation

        original_directory = os.getcwd()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            output, work = root / "packages/macos", root / "work/macos"
            for folder in (output, work):
                folder.mkdir(parents=True)
                (folder / "obsolete.dat").write_bytes(b"old macOS output")
            siblings = (root / "packages/android/game.apk", root / "packages/windows/game.exe",
                        root / "packages/web/index.html", root / "work/android/cache.dat")
            for sibling in siblings:
                sibling.parent.mkdir(parents=True, exist_ok=True)
                sibling.write_bytes(b"keep")

            def run_fixture(command):
                if command[0] == "ditto":
                    self.assertEqual(Path(command[-2]), output / "package")
                    self.assertTrue((output / "package/main.app/Contents/MacOS/main").is_file())
                    Path(command[-1]).write_bytes(b"macOS archive")
                else:
                    self.assertEqual(Path(command[command.index("--dist-dir") + 1]), output)
                    self.assertEqual(Path(command[command.index("--bdist-base") + 1]), work)
                    app = output / "main.app/Contents/MacOS/main"
                    app.parent.mkdir(parents=True)
                    app.write_bytes(b"macOS executable")
                    work.mkdir(parents=True)
                return subprocess.CompletedProcess(command, 0)

            try:
                with patch.object(macos_compilation, "REPO_ROOT", str(root)), \
                        patch.object(manifest, "MACOS_DIST_DIR", "packages/macos"), \
                        patch.object(manifest, "MACOS_BUILD_DIR", "work/macos"), \
                        patch.object(macos_compilation.subprocess, "run", side_effect=run_fixture), \
                        patch.object(macos_compilation, "reset_runtime_files"):
                    macos_compilation.main()
                for sibling in siblings:
                    self.assertEqual(sibling.read_bytes(), b"keep")
                self.assertFalse((output / "obsolete.dat").exists())
                self.assertFalse((work / "obsolete.dat").exists())
                self.assertEqual(len(list(output.glob("*.zip"))), 1)
                self.assertTrue((output / "package/README.txt").is_file())
            finally:
                os.chdir(original_directory)

    def test_github_build_deletes_the_run_only_after_every_build_is_downloaded(self):
        from compilation_scripts import build_github, multi_compilation

        self.assertEqual(multi_compilation.PLATFORM_SCRIPTS["github"], "build_github.py")
        zip_name = "GD5 MACOS fixture.zip"

        def build(fail_step=None):
            commands = []

            def run_fixture(command, **_kwargs):
                commands.append(command)
                step = " ".join(command[:3])
                stdout = {"git rev-parse --abbrev-ref": "main", "git rev-parse HEAD": "abc123",
                          "gh workflow run": "https://github.com/owner/repo/actions/runs/42"}.get(step, "")
                if command[:2] == ["gh", "api"]:
                    stdout = "abc123"
                # A failed download fails on gd5-web, after gd5-macos has downloaded.
                failed = step == fail_step and (step != "gh run download" or "gd5-web" in command)
                if step == "gh run download" and not failed:
                    target = Path(command[command.index("--dir") + 1])
                    target.mkdir(parents=True)
                    if "gd5-web" in command:
                        (target / "package").mkdir()
                        (target / "package" / "index.html").write_text("fixture", encoding="utf-8")
                    else:
                        with zipfile.ZipFile(target / zip_name, "w") as archive:
                            archive.writestr("README.txt", "fixture")
                return subprocess.CompletedProcess(command, 1 if failed else 0, stdout, "")

            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                (root / "dist/web").mkdir(parents=True)
                (root / "dist/web/obsolete.txt").write_text("old", encoding="utf-8")
                with patch.object(build_github.subprocess, "run", side_effect=run_fixture), \
                        patch.object(build_github, "verified_build_path", side_effect=lambda _root, relative: str(root / relative)):
                    code = build_github.main(["macos", "web"])
                published = {"macos": (root / "dist/macos" / zip_name).is_file(),
                             "web": (root / "dist/web/package/index.html").is_file(),
                             "old web kept": (root / "dist/web/obsolete.txt").is_file()}
            return code, published, commands

        code, published, commands = build()
        steps = [" ".join(command[:3]) for command in commands]
        self.assertEqual(code, 0)
        self.assertEqual(published, {"macos": True, "web": True, "old web kept": False})
        workflow = commands[steps.index("gh workflow run")]
        for selected in ("macos=true", "web=true", "windows=false", "linux=false"):
            self.assertIn(selected, workflow)
        self.assertEqual(steps[-4:], ["gh run watch", "gh run download", "gh run download", "gh run delete"])
        self.assertTrue(all("42" in command for command in commands[-4:]))
        for fail_step in ("gh run watch", "gh run download"):
            code, published, commands = build(fail_step)
            self.assertEqual(code, 1)
            # A failure leaves every dist/ folder as it was, and the run stays for its logs.
            self.assertEqual(published, {"macos": False, "web": False, "old web kept": True})
            self.assertNotIn(["gh", "run", "delete", "42"], commands)

    def test_multi_build_runs_local_builds_while_github_builds(self):
        from compilation_scripts import multi_compilation

        events, commands = [], {}

        class GitHubProcess:
            def __init__(self, command, **_kwargs):
                events.append("github started")
                self.stderr = io.StringIO("Downloading the Web build (1/1)...\n")

            def poll(self):
                return None

            def wait(self, timeout=None):
                events.append("github finished")
                return 0

        def run_fixture(command, **_kwargs):
            platform = Path(command[1]).stem
            events.append(platform)
            commands[platform] = command
            return subprocess.CompletedProcess(command, 0)

        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(multi_compilation, "MULTI_BUILD_PLATFORMS", ["github", "android", "windows7"]), \
                patch.object(multi_compilation, "GITHUB_PLATFORMS", ["web", "macos"]), \
                patch.object(multi_compilation, "GITHUB_LOG", Path(temporary) / "github.log"), \
                patch.object(multi_compilation.subprocess, "Popen", GitHubProcess), \
                patch.object(multi_compilation.subprocess, "run", side_effect=run_fixture), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(multi_compilation.main(), 0)
            logged = (Path(temporary) / "github.log").read_text(encoding="utf-8")
        # Windows 7 uses the wait. Android packages GitHub's web build, so it waits for GitHub.
        self.assertEqual(events, ["github started", "windows7_compilation", "github finished", "android_compilation"])
        self.assertIn("--skip-web-build", commands["android_compilation"])
        self.assertIn("[github] Downloading the Web build (1/1)...", output.getvalue())
        self.assertIn("Downloading the Web build", logged)

        with patch.object(multi_compilation, "MULTI_BUILD_PLATFORMS", ["github", "wsl"]), \
                patch.object(multi_compilation, "GITHUB_PLATFORMS", ["linux"]), \
                patch.object(multi_compilation.subprocess, "Popen", side_effect=AssertionError("github started")), \
                patch.object(multi_compilation.subprocess, "run", side_effect=AssertionError("build started")), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(multi_compilation.main(), 1)

    def test_windows7_build_validates_python_and_preserves_other_platform_outputs(self):
        from compilation_scripts import multi_compilation, windows7_compilation

        self.assertEqual(multi_compilation.PLATFORM_SCRIPTS["windows7"], "windows7_compilation.py")
        specs = windows7_compilation.filtered_win7_requirements(os.path.join(ROOT, "requirements.txt"))
        self.assertIn("pyinstaller", specs)
        self.assertTrue(any(spec.startswith("pygame-ce") for spec in specs))
        self.assertTrue(any(spec.startswith("quickjs-ng") for spec in specs))
        for excluded in ("cryptography", "open-dragoman", "mini-racer"):
            self.assertFalse(any(spec.lower().startswith(excluded) for spec in specs))

        original_directory = os.getcwd()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            output = root / "packages/windows7"
            output.mkdir(parents=True)
            (output / "obsolete.dat").write_bytes(b"old Windows 7 output")
            windows_keep = root / "packages/windows/main.exe"
            windows_keep.parent.mkdir(parents=True)
            windows_keep.write_bytes(b"keep Windows output")
            source = root / "runtime.py"
            source.write_text("# fixture\n", encoding="utf-8")
            fake_python = root / "win7_python.exe"
            fake_python.write_bytes(b"fixture")
            cache_root = root / "localappdata"
            req_file = root / "requirements.txt"
            req_file.write_text("pygame-ce==2.5.7\nmini-racer==0.14.1\n", encoding="utf-8")

            venv_calls = []

            def fake_env_run(command, **kwargs):
                venv_calls.append(command)
                if command[1:3] == ["-m", "venv"]:
                    venv_python = Path(command[3]) / "Scripts/python.exe"
                    venv_python.parent.mkdir(parents=True, exist_ok=True)
                    venv_python.write_bytes(b"venv python")
                return subprocess.CompletedProcess(command, 0)

            with patch.dict(os.environ, {"LOCALAPPDATA": str(cache_root)}), \
                    patch.object(windows7_compilation.subprocess, "run", side_effect=fake_env_run):
                venv_python = windows7_compilation._ensure_build_venv(str(fake_python), (3, 11), str(root), str(root))
                windows7_compilation._ensure_dependencies(venv_python, str(req_file))
                windows7_compilation._ensure_dependencies(venv_python, str(req_file))
            self.assertEqual(len(venv_calls), 2)
            self.assertEqual(venv_calls[0][1:3], ["-m", "venv"])
            self.assertEqual(venv_calls[1][1:4], ["-m", "pip", "install"])
            self.assertEqual(venv_calls[1][4:], ["pygame-ce==2.5.7", "pyinstaller"])

            def compile_fixture(command):
                self.assertEqual(command[0], str(fake_python))
                destination = root / command[command.index("--distpath") + 1]
                destination.mkdir(parents=True, exist_ok=True)
                (destination / "main.exe").write_bytes(b"compiled Windows 7 executable")
                return subprocess.CompletedProcess(command, 0)

            shim_file = root / "api-ms-win-core-path-l1-1-0.dll"
            shim_file.write_bytes(b"shim")

            try:
                with patch.object(windows7_compilation.sys, "platform", "win32"), \
                        patch.object(windows7_compilation, "_python_runtime_info",
                                     return_value=((3, 13), str(root), str(root))), \
                        patch.object(windows7_compilation, "find_python_dll", return_value="python313.dll"), \
                        patch.object(windows7_compilation, "windows8_python_dll_imports",
                                     return_value=["KERNEL32.dll!CopyFile2"]):
                    with self.assertRaises(SystemExit) as exited:
                        windows7_compilation.main(["--python", str(fake_python), "--skip-install"])
                    self.assertEqual(exited.exception.code, 1)

                with patch.object(windows7_compilation.sys, "platform", "win32"), \
                        patch.object(windows7_compilation, "REPO_ROOT", str(root)), \
                        patch.object(manifest, "WINDOWS7_DIST_DIR", "packages/windows7"), \
                        patch.object(windows7_compilation, "_python_runtime_info",
                                     return_value=((3, 11), str(root), str(root))), \
                        patch.object(windows7_compilation, "find_python_dll", return_value="python311.dll"), \
                        patch.object(windows7_compilation, "windows8_python_dll_imports",
                                     return_value=["api-ms-win-core-path-l1-1-0.dll",
                                                   "api-ms-win-core-path-l1-1-0.dll!PathCchCombineEx"]), \
                        patch.object(windows7_compilation.subprocess, "run", side_effect=compile_fixture) as run_mock, \
                        patch.object(windows7_compilation, "distributed_files", return_value=[
                            (source, Path("runtime.py"))]), \
                        patch.object(windows7_compilation, "reset_runtime_files"):
                    windows7_compilation.main(["--python", str(fake_python), "--path-shim", str(shim_file), "--skip-install"])
                self.assertIn(f"{shim_file};.", run_mock.call_args.args[0])
                self.assertEqual(windows_keep.read_bytes(), b"keep Windows output")
                self.assertFalse((output / "obsolete.dat").exists())
                self.assertEqual((output / "main.exe").read_bytes(), b"compiled Windows 7 executable")
                archives = list(output.glob("GD5 WINDOWS 7 *.zip"))
                self.assertEqual(len(archives), 1)
                with zipfile.ZipFile(archives[0]) as archive:
                    self.assertEqual(set(archive.namelist()), {"main.exe", "runtime.py"})
            finally:
                os.chdir(original_directory)

    def test_windows7_music_rendering_caches_ogg_and_preserves_metadata(self):
        from compilation_scripts import windows7_compilation

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            dist_dir = root / "dist"
            album_dir = dist_dir / "assets/music/Album"
            album_dir.mkdir(parents=True)
            song_json = album_dir / "Track.json"
            song_payload = json.dumps({"format": "BeepBox", "channels": []})
            song_json.write_text(song_payload, encoding="utf-8")
            volumes_json = album_dir / "volumes.json"
            volumes_json.write_text('{"Track": 0.7}', encoding="utf-8")
            icon_png = album_dir / "icon.png"
            icon_png.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
            cache_root = root / "localappdata"

            render_calls = []

            def fake_render(beepbox_audio, context, song):
                render_calls.append(song["format"])
                return b"\x00\x00\x00\x00"

            def fake_encode(ffmpeg_exe, pcm_bytes, sample_rate, output_path):
                Path(output_path).parent.mkdir(parents=True, exist_ok=True)
                Path(output_path).write_bytes(b"OggSfixture")

            class _NoopStack:
                def close(self):
                    pass

            with patch.dict(os.environ, {"LOCALAPPDATA": str(cache_root)}), \
                    patch("beepbox_audio._synth_source", return_value="/* synth */"), \
                    patch.object(windows7_compilation, "_find_ffmpeg_exe", return_value="ffmpeg.exe"), \
                    patch.object(windows7_compilation, "_open_js_synth_context",
                                 return_value=(_NoopStack(), object())), \
                    patch.object(windows7_compilation, "_render_song_pcm", side_effect=fake_render), \
                    patch.object(windows7_compilation, "_encode_pcm_to_ogg", side_effect=fake_encode):
                windows7_compilation.render_win7_beepbox_music(str(dist_dir))
                self.assertEqual(len(render_calls), 1)
                self.assertFalse(song_json.exists())
                self.assertEqual((album_dir / "Track.ogg").read_bytes(), b"OggSfixture")
                self.assertEqual(volumes_json.read_text(encoding="utf-8"), '{"Track": 0.7}')
                self.assertTrue(icon_png.is_file())

                # Second run with the same song content must hit the OGG cache.
                (album_dir / "Track.ogg").unlink()
                song_json.write_text(song_payload, encoding="utf-8")
                windows7_compilation.render_win7_beepbox_music(str(dist_dir))
                self.assertEqual(len(render_calls), 1)
                self.assertEqual((album_dir / "Track.ogg").read_bytes(), b"OggSfixture")

    def test_web_export_preserves_siblings_and_separates_archive_from_runtime(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            source = root / "browser-output"
            source.mkdir()
            (source / "index.html").write_text("game", encoding="utf-8")
            (source / "game.apk").write_bytes(b"game bundle")
            archive = root / "release.zip"
            archive.write_bytes(b"web archive")
            output = root / "packages/web"
            output.mkdir(parents=True)
            (output / "obsolete.dat").write_bytes(b"old")
            siblings = [root / "packages" / name / "keep.dat" for name in ("windows", "macos", "android")]
            for sibling in siblings:
                sibling.parent.mkdir()
                sibling.write_bytes(b"keep")
            with patch.object(manifest, "WEB_DIST_DIR", "packages/web"), \
                    patch.object(manifest, "WEB_CONTENT_DIR", "packages/web/package"):
                content, release = support.export_web_build(root, source, archive, "GD5 WEB fixture.zip")
                self.assertEqual((content / "index.html").read_text(), "game")
                self.assertEqual((content / "game.apk").read_bytes(), b"game bundle")
                self.assertEqual(release.read_bytes(), b"web archive")
                self.assertEqual(list(content.glob("*.zip")), [])
                self.assertFalse((output / "obsolete.dat").exists())
                # A failed rebuild must leave the previous exported package available.
                with self.assertRaises(FileNotFoundError):
                    support.export_web_build(root, source, root / "missing.zip", "new.zip")
                self.assertEqual(release.read_bytes(), b"web archive")
            for sibling in siblings:
                self.assertEqual(sibling.read_bytes(), b"keep")


if __name__ == "__main__":
    unittest.main()
