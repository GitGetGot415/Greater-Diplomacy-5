"""Build GD5's macOS release on a GitHub Actions Mac and download it.

Usage: python compilation_scripts/build_macos_ci.py

py2app builds only on macOS, so this launcher starts the macOS job of
.github/workflows/build.yml with the GitHub CLI (gh), waits for it, copies its
zip into dist/macos, and then deletes the run with its logs and zip. GitHub
builds the commit that is on GitHub, so push the current branch first.
"""

from pathlib import Path
import re
import subprocess
import sys
import tempfile


REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = "build.yml"
ARTIFACT = "gd5-macos"
WATCH_INTERVAL_SECONDS = "15"

# Direct invocation puts compilation_scripts on sys.path, so add the repository root.
if __name__ == "__main__" and str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from compilation_scripts import build_manifest as manifest
from compilation_scripts.build_support import publish_archive, verified_build_path


class BuildError(RuntimeError):
    pass


def run(command, *, capture=True):
    """Run git or gh in the repository and stop with its message when it fails."""
    result = subprocess.run(command, cwd=REPO_ROOT, capture_output=capture, text=True,
                            encoding="utf-8", errors="replace")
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
        print(f"Warning: GitHub builds commit {local[:9]}. Your uncommitted changes are not in the Mac build.", flush=True)
    return branch


def start_run(branch):
    """Start the macOS job only and return the run's ID."""
    output = run(["gh", "workflow", "run", WORKFLOW, "--ref", branch, "-f", "platforms=macos"])
    # gh prints the run's URL, or a "gh run view <id>" hint, when GitHub returns the run.
    match = re.search(r"(?:/actions/runs/|gh run view )(\d+)", output)
    if not match:
        raise BuildError(f"gh started the workflow but did not return its run, so this script cannot wait for it or delete it. "
                         f"Update gh, then delete that run on the Actions tab. Output: {output}")
    print(f"Started the macOS build on GitHub (run {match.group(1)}).", flush=True)
    return match.group(1)


def download_archive(run_id, output_dir):
    with tempfile.TemporaryDirectory(prefix="gd5-macos-ci-") as scratch:
        run(["gh", "run", "download", run_id, "--name", ARTIFACT, "--dir", scratch])
        archives = list(Path(scratch).glob("*.zip"))
        if len(archives) != 1:
            raise BuildError(f"The {ARTIFACT} download did not contain exactly one .zip archive.")
        publish_archive(archives[0], output_dir, "macOS")


def main():
    run_id = None
    try:
        run(["gh", "auth", "status"])
        output_dir = Path(verified_build_path(REPO_ROOT, manifest.MACOS_DIST_DIR))
        run_id = start_run(pushed_branch())
        # Show gh's live progress. A failed build keeps its run so that its logs stay readable.
        try:
            run(["gh", "run", "watch", run_id, "--exit-status", "--interval", WATCH_INTERVAL_SECONDS], capture=False)
        except BuildError as error:
            raise BuildError(f"The macOS build failed on GitHub. Its run and logs are kept: "
                             f"gh run view {run_id} --log-failed") from error
        download_archive(run_id, output_dir)
        # Delete only after the zip is in dist/macos, so a failed download loses nothing.
        try:
            run(["gh", "run", "delete", run_id])
        except BuildError as error:
            raise BuildError(f"The zip is in {output_dir}, but the run was not deleted. "
                             f"Delete it with: gh run delete {run_id}. ({error})") from error
        print(f"Deleted GitHub run {run_id} with its logs and zip.", flush=True)
        return 0
    except FileNotFoundError:
        print("macOS build failed: install the GitHub CLI (gh) and run gh auth login.", file=sys.stderr)
        return 1
    except (BuildError, OSError) as error:
        print(f"macOS build failed: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        if run_id:
            print(f"\nStopped waiting. The build continues on GitHub and its run is not deleted: gh run view {run_id}",
                  file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
