"""Update GD5's tracked asset copy from a local Global-Assets repository."""

import argparse
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from data.io.game_files import GLOBAL_ASSET_FOLDERS, GLOBAL_ASSETS_DIR


REVISION_FILE = ROOT / f"{GLOBAL_ASSETS_DIR}.commit"


def git(repository, *arguments, input_data=None):
    return subprocess.run(["git", "-C", str(repository), *arguments], input=input_data,
                          stdout=subprocess.PIPE, check=True).stdout


def resolve_commit(repository, revision):
    return git(repository, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}").decode("ascii").strip()


def sync(repository, revision):
    previous = resolve_commit(repository, REVISION_FILE.read_text(encoding="ascii").strip())
    current = resolve_commit(repository, revision)
    if current == previous:
        print(f"GD5 already records Global-Assets commit {current}.")
        return

    patch = git(repository, "diff", "--binary", "--no-ext-diff", "--no-textconv", "--no-renames",
                "--src-prefix=a/", "--dst-prefix=b/", previous, current, "--", *GLOBAL_ASSET_FOLDERS)
    if patch:
        git(ROOT, "apply", f"--directory={GLOBAL_ASSETS_DIR}", "--whitespace=nowarn", "-", input_data=patch)
    REVISION_FILE.write_text(f"{current}\n", encoding="ascii")
    print(f"Updated GD5's Global-Assets copy to {current}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision", nargs="?", default="HEAD", help="Commit, tag, or branch in the local asset repository.")
    parser.add_argument("--repo", type=Path, default=ROOT.parent / "Global-Assets", help="Path to the local Global-Assets repository.")
    args = parser.parse_args()
    try:
        sync(args.repo.resolve(), args.revision)
    except OSError as error:
        parser.exit(1, f"{error}\n")
    except subprocess.CalledProcessError as error:
        parser.exit(error.returncode, "Git could not update the GD5 asset copy. Check the Git error above.\n")


if __name__ == "__main__":
    main()
