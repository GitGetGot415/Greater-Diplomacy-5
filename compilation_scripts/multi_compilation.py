"""Build several platforms in one run by calling each platform's build script in turn.

"github" runs in the background while the local builds run one after the other.
"""

import os
from pathlib import Path
import subprocess
import sys
import threading


SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent

# Platforms built by this script, in order. Add or remove names from PLATFORM_SCRIPTS.
# Keep "web", or "github" with "web" in GITHUB_PLATFORMS, before "android":
# Android then packages that web build instead of rebuilding it. A build that
# needs GitHub's output waits for "github" and runs after the other local builds.
MULTI_BUILD_PLATFORMS = ["github", "web", "android", "windows", "windows7", "wsl"]

# "github",

# Platforms that "github" builds on GitHub Actions and downloads into dist/.
GITHUB_PLATFORMS = ["macos"]

# Every platform this script can build, and the build script that makes it.
# macOS builds only on a Mac because its script zips with ditto, and Linux
# builds only on Linux because PyInstaller does not cross-compile. Name either
# one in MULTI_BUILD_PLATFORMS when running this script on that operating
# system. From Windows, "wsl" builds Linux through WSL and "github" builds the
# platforms in GITHUB_PLATFORMS on GitHub Actions.
PLATFORM_SCRIPTS = {
    "github": "build_github.py",
    "windows": "windows_compilation.py",
    "windows7": "windows7_compilation.py",
    "linux": "linux_compilation.py",
    "wsl": "build_linux_wsl.py",
    "web": "html_compilation.py",
    "android": "android_compilation.py",
    "macos": "macos_compilation.py",
}

# Local builds that write the dist/ folder of another platform name.
LOCAL_OUTPUTS = {"wsl": "linux"}

# gh's live progress goes here. The terminal shows build_github.py's status lines.
GITHUB_LOG = REPO_ROOT / "build" / "logs" / "github.log"


def build_command(platform, built):
    command = [sys.executable, str(SCRIPTS_DIR / PLATFORM_SCRIPTS[platform])]
    if platform == "github":
        command.extend(GITHUB_PLATFORMS)
    web_built = "web" in built or ("github" in built and "web" in GITHUB_PLATFORMS)
    if platform == "android" and web_built:
        command.append("--skip-web-build")
    return command


def needs_github(platform):
    """Android packages the web build, so it waits when GitHub makes that build."""
    return "github" in MULTI_BUILD_PLATFORMS and platform == "android" and "web" in GITHUB_PLATFORMS


class GitHubBuild:
    """build_github.py in the background, with its status lines shown and gh's progress logged."""

    def __init__(self):
        GITHUB_LOG.parent.mkdir(parents=True, exist_ok=True)
        self.log = GITHUB_LOG.open("w", encoding="utf-8")
        print(f"\n===== Building github in the background (gh progress: {GITHUB_LOG}) =====", flush=True)
        self.process = subprocess.Popen(
            build_command("github", []), cwd=REPO_ROOT, stdout=self.log, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", env=dict(os.environ, PYTHONUNBUFFERED="1"))
        self.relay = threading.Thread(target=self._show_status, daemon=True)
        self.relay.start()

    def _show_status(self):
        for line in self.process.stderr:
            print(f"[github] {line.rstrip()}", flush=True)
            self.log.write(line)
            self.log.flush()

    def finish(self):
        """Wait for the GitHub build and return its exit code."""
        if self.process.poll() is None:
            print("\n===== Waiting for the GitHub builds =====", flush=True)
        code = self.process.wait()
        self.relay.join()
        self.log.close()
        if code != 0:
            print(f"github failed. Its full output is in {GITHUB_LOG}.", flush=True)
        return code


def main():
    unknown = [name for name in MULTI_BUILD_PLATFORMS if name not in PLATFORM_SCRIPTS]
    if unknown:
        print(f"Unknown platforms in MULTI_BUILD_PLATFORMS: {', '.join(unknown)}. "
              f"Choose from: {', '.join(PLATFORM_SCRIPTS)}.", file=sys.stderr)
        return 1
    local = [name for name in MULTI_BUILD_PLATFORMS if name != "github"]
    if "github" in MULTI_BUILD_PLATFORMS:
        overlap = [name for name in local if LOCAL_OUTPUTS.get(name, name) in GITHUB_PLATFORMS]
        if overlap:
            print(f"{', '.join(overlap)} and github would both write the same dist/ folder. "
                  "Remove the platform from MULTI_BUILD_PLATFORMS or GITHUB_PLATFORMS.", file=sys.stderr)
            return 1
    # Builds that need GitHub's output go last, so the others use the wait.
    local.sort(key=needs_github)
    built, failed = [], []
    github = GitHubBuild() if "github" in MULTI_BUILD_PLATFORMS else None

    def finish_github():
        nonlocal github
        (built if github.finish() == 0 else failed).append("github")
        github = None

    try:
        for platform in local:
            if github and needs_github(platform):
                finish_github()
            print(f"\n===== Building {platform} =====", flush=True)
            # Each build runs in its own process; the scripts change directory and exit on failure.
            result = subprocess.run(build_command(platform, built), cwd=REPO_ROOT)
            (built if result.returncode == 0 else failed).append(platform)
        if github:
            finish_github()
    except KeyboardInterrupt:
        # Ctrl+C also reaches build_github.py, which reports that its run continues on GitHub.
        if github:
            try:
                github.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                github.process.kill()
            github.finish()
        print("\nStopped.", file=sys.stderr)
        return 130
    print("\n===== Multi-build summary =====")
    print(f"Built: {', '.join(built) or 'none'}")
    if failed:
        print(f"Failed: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
