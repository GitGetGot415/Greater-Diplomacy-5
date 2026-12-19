"""Build GD5 releases on GitHub Actions and download them into dist/.

Usage: python compilation_scripts/build_github.py [windows] [web] [macos] [linux]

With no platform names, all four build. The script starts one run of
.github/workflows/build.yml with the GitHub CLI (gh), waits for it, copies each
build into its dist/ folder, and then deletes the run with its logs and builds.
GitHub builds the commit that is on GitHub, so push the current branch first.

This script's own status lines and errors go to stderr, and gh's live progress
goes to stdout. multi_compilation.py shows stderr and writes stdout to a log.
"""

import argparse
from pathlib import Path
import re
import subprocess
import sys
import tempfile


REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = "build.yml"
WATCH_INTERVAL_SECONDS = "15"

# Direct invocation puts compilation_scripts on sys.path, so add the repository root.
if __name__ == "__main__" and str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from compilation_scripts import build_manifest as manifest
from compilation_scripts.build_support import publish_archive, publish_directory, verified_build_path

# Workflow input: (uploaded artifact, local folder, label). The web artifact is the
# whole dist/web folder. Each other artifact holds one release archive.
PLATFORMS = {
    "windows": ("gd5-windows", manifest.WINDOWS_DIST_DIR, "Windows"),
    "web": ("gd5-web", manifest.WEB_DIST_DIR, "Web"),
    "macos": ("gd5-macos", manifest.MACOS_DIST_DIR, "macOS"),
    "linux": ("gd5-linux", manifest.LINUX_DIST_DIR, "Linux"),
}
FOLDER_PLATFORMS = ("web",)


class BuildError(RuntimeError):
    pass


def status(message):
    """Show a step of this script. See the module docstring for why this is stderr."""
    print(message, file=sys.stderr, flush=True)


def run(command, *, capture=True):
    """Run git or gh in the repository and stop with its message when it fails.

    Uncaptured output, which is gh's live progress, all goes to stdout.
    """
    streams = {"capture_output": True} if capture else {"stderr": subprocess.STDOUT}
    result = subprocess.run(command, cwd=REPO_ROOT, text=True, encoding="utf-8", errors="replace", **streams)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip() if capture else ""
        raise BuildError(f"{' '.join(command[:3])} failed (exit {result.returncode}). {detail}".strip())
    return result.stdout.strip() if capture else ""


def pushed_branch():
    """Return the current branch when GitHub has the same commit as this folder."""
    branch = run(["git", "rev-parse", "--abbrev-ref", "HEAD"])
    if branch == "HEAD":
        raise BuildError("Switch to a branch first. GitHub can build only a pushed branch.")
    local = run(["git", "rev-parse", "HEAD"])
    try:
        remote = run(["gh", "api", f"repos/{{owner}}/{{repo}}/commits/{branch}", "--jq", ".sha"])
    except BuildError as error:
        raise BuildError(f"GitHub does not have the branch {branch}. Push it first. ({error})") from error
    if remote != local:
        raise BuildError(f"The branch {branch} on GitHub is at {remote[:9]}, but this folder is at {local[:9]}. "
                         "Push or pull so that they match.")
    if run(["git", "status", "--porcelain"]):
        status(f"Warning: GitHub builds commit {local[:9]}. Your uncommitted changes are not in these builds.")
    return branch


def start_run(branch, platforms):
    """Start the selected jobs only and return the run's ID."""
    inputs = [arg for name in PLATFORMS for arg in ("-f", f"{name}={str(name in platforms).lower()}")]
    output = run(["gh", "workflow", "run", WORKFLOW, "--ref", branch, *inputs])
    # gh prints the run's URL, or a "gh run view <id>" hint, when GitHub returns the run.
    match = re.search(r"(?:/actions/runs/|gh run view )(\d+)", output)
    if not match:
        raise BuildError(f"gh started the workflow but did not return its run, so this script cannot wait for it or delete it. "
                         f"Update gh, then delete that run on the Actions tab. Output: {output}")
    status(f"Started the {', '.join(PLATFORMS[name][2] for name in platforms)} builds on GitHub (run {match.group(1)}). "
           "Waiting for them to finish...")
    return match.group(1)


def download_builds(run_id, platforms):
    """Download every build before any dist/ folder changes, then publish each one."""
    with tempfile.TemporaryDirectory(prefix="gd5-github-") as scratch:
        downloads = {}
        for number, name in enumerate(platforms, 1):
            artifact, _, label = PLATFORMS[name]
            target = Path(scratch) / name
            status(f"Downloading the {label} build ({number}/{len(platforms)})...")
            run(["gh", "run", "download", run_id, "--name", artifact, "--dir", str(target)])
            size = sum(path.stat().st_size for path in target.rglob("*") if path.is_file())
            status(f"Downloaded the {label} build ({size / 1_000_000:.1f} MB).")
            if name not in FOLDER_PLATFORMS:
                archives = [path for path in target.iterdir() if path.is_file()]
                if len(archives) != 1:
                    raise BuildError(f"The {artifact} download did not contain exactly one archive.")
                target = archives[0]
            downloads[name] = target
        status(f"Copying the builds into {', '.join(PLATFORMS[name][1] for name in downloads)}...")
        for name, source in downloads.items():
            _, dist_dir, label = PLATFORMS[name]
            destination = verified_build_path(REPO_ROOT, dist_dir)
            if name in FOLDER_PLATFORMS:
                publish_directory(source, destination, label)
            else:
                publish_archive(source, destination, label)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("platforms", nargs="*", choices=list(PLATFORMS), metavar="platform",
                        help=f"Platforms to build: {', '.join(PLATFORMS)} (default: all)")
    platforms = list(dict.fromkeys(parser.parse_args(argv).platforms)) or list(PLATFORMS)
    run_id = None
    try:
        run(["gh", "auth", "status"])
        run_id = start_run(pushed_branch(), platforms)
        # Show gh's live progress. A failed build keeps its run so that its logs stay readable.
        try:
            run(["gh", "run", "watch", run_id, "--exit-status", "--interval", WATCH_INTERVAL_SECONDS], capture=False)
        except BuildError as error:
            raise BuildError(f"A build failed on GitHub. Nothing was downloaded, and the run and its logs are kept: "
                             f"gh run view {run_id} --log-failed") from error
        status("The GitHub builds finished.")
        try:
            download_builds(run_id, platforms)
        except BuildError as error:
            raise BuildError(f"{error} The dist/ folders did not change, and the run is kept: gh run view {run_id}") from error
        # Delete only after every build is in dist/, so a failed download loses nothing.
        try:
            run(["gh", "run", "delete", run_id])
        except BuildError as error:
            raise BuildError(f"The builds are in dist/, but the run was not deleted. "
                             f"Delete it with: gh run delete {run_id}. ({error})") from error
        status(f"Deleted GitHub run {run_id} with its logs and builds.")
        return 0
    except FileNotFoundError:
        print("GitHub build failed: install the GitHub CLI (gh) and run gh auth login.", file=sys.stderr)
        return 1
    except (BuildError, OSError) as error:
        print(f"GitHub build failed: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        if run_id:
            print(f"\nStopped. The builds continue on GitHub and the run is not deleted: gh run view {run_id}",
                  file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
