"""Stage release files without initializing game or native audio engines."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from compilation_scripts import android_runtime, build_manifest as manifest
from data.io.game_files import LOCAL_ASSETS_DIR, asset_files, asset_source_root
from data.io.starting_defaults import write_preference_defaults


def is_git_ignored(path):
    try:
        return subprocess.run(["git", "check-ignore", "-q", str(Path(path).resolve())],
                              cwd=Path(path).resolve().parent).returncode == 0
    except OSError as error:
        print(f"Error checking git ignore for {path}: {error}")
        return False


def git_ignored_paths(root, paths):
    """Check one inventory with Git. Discard the result after this inventory."""
    names = dict.fromkeys(os.fsencode(Path(path).resolve()) for path in paths)
    if not names:
        return set()
    try:
        result = subprocess.run(
            ["git", "check-ignore", "--stdin", "-z"], cwd=root,
            input=b"\0".join(names) + b"\0", capture_output=True)
    except OSError as error:
        print(f"Error checking git ignore for {root}: {error}")
        return set()
    if result.returncode not in (0, 1):
        print(f"Error checking git ignore for {root}: {os.fsdecode(result.stderr).strip()}")
        return set()
    return {Path(os.fsdecode(name)).resolve() for name in result.stdout.split(b"\0") if name}


def include_asset(path, platform, *, ignore_check=None):
    # Import the audio file predicate only. It does not initialize an engine.
    from beepbox_audio import has_beepbox_replacement
    if ignore_check is None:
        ignore_check = is_git_ignored
    if ignore_check(path):
        return False
    if has_beepbox_replacement(str(path)):
        if platform == "windows7":
            return True
        # Web cannot use a replacement JSON which its own filter excludes.
        return platform == "web" and ignore_check(Path(path).with_suffix(".json"))
    return True


def include_file(path, relative, platform, *, ignore_check=None):
    """Apply common filters and retain each platform's source policy."""
    relative = Path(relative)
    parts = relative.parts
    if "__pycache__" in parts:
        return False
    root = parts[0]
    if root in manifest.EMPTY_DIRS:
        return False
    if root == "scenarios" and "map_editor" in parts:
        return False
    if root == manifest.ASSETS_ROOT_DIR:
        return include_asset(path, platform, ignore_check=ignore_check)
    if platform == "web":
        return not any(relative.as_posix().startswith(pkg.replace(".", "/") + "/")
                       for pkg in manifest.WEB_EXCLUDED_SUBPACKAGES)
    if root == "data":
        # Windows and Linux both ship a PyInstaller one-file executable with
        # loose sources beside it, so both carry the same data inventory.
        return path.suffix in (".py", ".json") if platform in ("windows", "windows7", "linux") else (
            path.suffix == ".py" or relative.as_posix().startswith("data/json/"))
    if root in manifest.SOURCE_PACKAGES:
        return path.suffix == ".py"
    return True


def distributed_files(root, platform):
    """Yield source and relative paths. Do not read local save directories."""
    if platform not in ("windows", "windows7", "linux", "macos", "web"):
        raise ValueError(f"Unknown build platform: {platform}")
    root = Path(root).resolve()
    sources = manifest.WEB_SOURCE_FILES if platform == "web" else manifest.DESKTOP_SOURCE_FILES
    if platform == "macos":
        sources = tuple(name for name in sources if name != "main.py") + ("mac64-libsoloud.dylib",)
    for name in sources:
        yield root / name, Path(name)
    for directory in manifest.SOURCE_PACKAGES + manifest.DATA_DIRS:
        ignore_check = None
        if directory == manifest.ASSETS_ROOT_DIR:
            candidates = list(asset_files(root))
            # Include companion JSON paths so web audio keeps its existing filter rule.
            ignored = git_ignored_paths(root, [entry for path, _ in candidates for entry in (path, path.with_suffix(".json"))])
            ignore_check = lambda path: Path(path).resolve() in ignored
        else:
            candidates = []
            for parent, directories, filenames in os.walk(root / directory):
                directories[:] = [name for name in directories if name != "__pycache__"]
                relative = Path(parent).relative_to(root)
                candidates.extend((root / relative / name, relative / name) for name in filenames)
        for path, relative in candidates:
            if include_file(path, relative, platform, ignore_check=ignore_check):
                yield path, relative


def reset_runtime_files(destination):
    destination = Path(destination)
    for directory in manifest.EMPTY_DIRS:
        (destination / directory).mkdir(parents=True, exist_ok=True)
    json_dir = destination / "data" / "json"
    if json_dir.is_dir():
        write_preference_defaults(json_dir)


def stage_release(root, destination, platform):
    """Copy release material into an empty destination owned by the caller."""
    destination = Path(destination).resolve()
    if destination.exists() and any(destination.iterdir()):
        raise ValueError(f"Staging destination must be empty: {destination}")
    destination.mkdir(parents=True, exist_ok=True)
    for source, relative in distributed_files(root, platform):
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    reset_runtime_files(destination)


def mac_data_files(root):
    grouped = {}
    for source, relative in distributed_files(root, "macos"):
        grouped.setdefault(str(relative.parent), []).append(str(source))
    return list(grouped.items())


def export_web_build(root, web_output, archive, archive_name):
    """Export runnable files and their ZIP without including the ZIP in the runtime."""
    root, web_output, archive = Path(root).resolve(), Path(web_output).resolve(), Path(archive)
    if not (web_output / "index.html").is_file():
        raise FileNotFoundError(f"Web build produced no index.html in {web_output}")
    if not archive.is_file():
        raise FileNotFoundError(f"Web build produced no release archive at {archive}")
    destination = Path(verified_build_path(root, manifest.WEB_DIST_DIR))
    content = Path(verified_build_path(root, manifest.WEB_CONTENT_DIR))
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(web_output, content)
    exported_archive = destination / archive_name
    shutil.copy2(archive, exported_archive)
    return content, exported_archive


def stage_android_project(root, web_output, destination):
    """Refresh the wrapper and web assets, retaining Gradle's incremental build cache."""
    root, web_output = Path(root).resolve(), Path(web_output).resolve()
    destination = Path(verified_build_path(root, destination))
    if not (web_output / "index.html").is_file():
        raise FileNotFoundError("No web build found. Run html_compilation.py first.")
    index = (web_output / "index.html").read_text(encoding="utf-8")
    android_runtime.validate_web_runtime(index)
    runtime_cache = Path(verified_build_path(root, "build/android/runtime"))
    android_runtime.download_runtime(runtime_cache)
    for relative in manifest.ANDROID_PROJECT_FILES:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / manifest.ANDROID_PROJECT_DIR / relative, target)
    # ZIP extraction on macOS does not always retain the wrapper's executable bit.
    (destination / "gradlew").chmod(0o755)
    assets = Path(verified_build_path(root, destination / "app/src/main/assets/www"))
    if assets.exists():
        shutil.rmtree(assets)
    shutil.copytree(web_output, assets,
                    ignore=shutil.ignore_patterns(*manifest.ANDROID_WEB_EXCLUDED_PATTERNS))
    # AAPT expands .gz assets and drops their suffix, even with noCompress.
    # Keep the gzip bytes Pygbag expects and change only the Android copy's URL.
    index_path = assets / "index.html"
    for archive in assets.glob("*.tar.gz"):
        bundled = archive.with_name(archive.name + ".bin")
        archive.rename(bundled)
        index = index.replace(archive.name, bundled.name)
    index_path.write_text(index, encoding="utf-8")
    runtime = Path(verified_build_path(root, destination / "app/src/main/assets/runtime"))
    if runtime.exists():
        shutil.rmtree(runtime)
    for relative in manifest.ANDROID_RUNTIME_FILES:
        target = runtime / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(runtime_cache / relative, target)
    mismatches = png_signature_mismatches(assets)
    icon = root / asset_source_root(root, LOCAL_ASSETS_DIR) / manifest.ANDROID_ICON
    with icon.open("rb") as stream:
        if stream.read(8) != b"\x89PNG\r\n\x1a\n":
            mismatches.append(str(icon))
    if mismatches:
        raise ValueError("Android PNG files have invalid signatures: " + ", ".join(mismatches))
    icon_target = destination / "app/src/main/res/drawable/icon.png"
    icon_target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(icon, icon_target)


def png_signature_mismatches(root):
    """Return staged PNG paths whose content has another file format."""
    mismatches = []
    for path in Path(root).rglob("*.png"):
        with path.open("rb") as stream:
            if stream.read(8) != b"\x89PNG\r\n\x1a\n":
                mismatches.append(str(path))
    return mismatches


def publish_archive(archive, output_dir, label):
    """Keep any previous archive available until the new copy completes."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    destination = output_dir / Path(archive).name
    with tempfile.NamedTemporaryFile(dir=output_dir, prefix=".gd5-pending-", delete=False) as pending:
        temporary = Path(pending.name)
    try:
        shutil.copyfile(archive, temporary)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"{label} archive ready: {destination}", flush=True)


def publish_directory(source, destination, label):
    """Replace destination with a copy of source only after the copy completes."""
    destination = Path(destination)
    pending = destination.with_name(f".gd5-pending-{destination.name}")
    if pending.exists():
        shutil.rmtree(pending)
    shutil.copytree(source, pending)
    if destination.exists():
        shutil.rmtree(destination)
    pending.rename(destination)
    print(f"{label} build ready: {destination}", flush=True)


def verified_build_path(root, relative):
    """Check the final target before build cleanup or moves."""
    root = Path(root).resolve()
    path = (root / relative).resolve()
    if path == root or root not in path.parents:
        raise ValueError(f"Build target is outside the repository: {path}")
    return str(path)


def stage_distributed_files(repo_root, dist_dir, platform_name, *,
                            files_fn=distributed_files, reset_fn=reset_runtime_files):
    """Copy manifest-listed runtime files into dist_dir and reset runtime state."""
    os.makedirs(dist_dir, exist_ok=True)
    for source, relative in files_fn(repo_root, platform_name):
        target = os.path.join(dist_dir, relative)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copy2(source, target)
    reset_fn(dist_dir)


def run_pyinstaller_build(*, repo_root, dist_relative, platform_name, label,
                          pyinstaller_args, archive_base, archive_format, archive_ext,
                          executable_mode=None, python_executable=None, run_cmd=subprocess.run,
                          files_fn=distributed_files, reset_fn=reset_runtime_files,
                          post_stage_fn=None):
    """Clean dist output, run PyInstaller, stage files, and write the release archive."""
    os.chdir(repo_root)
    dist_dir = verified_build_path(repo_root, dist_relative)
    if os.path.exists(dist_dir):
        print(f"Cleaning {label} output folder: {dist_dir}...")
        shutil.rmtree(dist_dir)
    result = run_cmd([python_executable or sys.executable, "-m", "PyInstaller"] + pyinstaller_args)
    # PyInstaller writes main.spec from these arguments. build_manifest owns
    # the arguments, so the generated copy is removed instead of kept.
    spec_file = os.path.join(repo_root, "main.spec")
    if os.path.exists(spec_file):
        os.remove(spec_file)
    if result.returncode != 0:
        print("PyInstaller failed.")
        sys.exit(result.returncode)
    print("PyInstaller finished successfully.")
    stage_distributed_files(repo_root, dist_dir, platform_name,
                            files_fn=files_fn, reset_fn=reset_fn)
    if post_stage_fn is not None:
        post_stage_fn(dist_dir)
    if executable_mode is not None:
        executable = os.path.join(dist_dir, "main")
        if os.path.exists(executable):
            os.chmod(executable, executable_mode)
    shutil.make_archive(archive_base, archive_format, dist_dir)
    archive_filename = f"{archive_base}.{archive_ext}"
    destination = os.path.join(dist_dir, archive_filename)
    if os.path.exists(destination):
        os.remove(destination)
    shutil.move(archive_filename, destination)
    print(f"{label} build archive created at: {destination}")
