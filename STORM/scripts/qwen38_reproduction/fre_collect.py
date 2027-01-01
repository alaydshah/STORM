"""Stage scoreable source changes without staging generated benchmark payloads."""

from pathlib import Path
import os
import shlex
import subprocess
import sys
import time

MAX_FILE_BYTES = 10 * 1024 * 1024
GENERATED_SUFFIXES = (
    ".ckpt", ".h5", ".hdf5", ".npy", ".npz", ".parquet", ".pt", ".pth",
    ".safetensors", ".tar", ".tar.gz", ".tar.xz", ".zip",
)


def git(*args, input=None):
    return subprocess.run(["git", "--literal-pathspecs", *args], input=input,
                          capture_output=True, check=True)


def paths(output):
    return {os.fsdecode(path) for path in output.split(b"\0") if path}


def pathspec(names):
    return b"".join(os.fsencode(name) + b"\0" for name in sorted(names))


def collect(author, message):
    committed = paths(git("ls-tree", "-r", "--name-only", "-z", "HEAD").stdout)
    candidates = paths(git("ls-files", "--cached", "--others", "--exclude-standard", "-z").stdout)
    selected, excluded = set(), set()
    for name in candidates:
        path = Path(name)
        try:
            size = path.lstat().st_size
        except FileNotFoundError:
            if name in committed:
                selected.add(name)
            continue
        if size > MAX_FILE_BYTES or (name not in committed and name.endswith(GENERATED_SUFFIXES)):
            excluded.add(name)
        elif path.is_symlink() and not path.resolve().is_relative_to(Path.cwd()):
            excluded.add(name)
        elif path.is_symlink() or path.is_file():
            selected.add(name)

    staged = paths(git("diff", "--cached", "--name-only", "-z").stdout)
    if unwanted := (excluded | (staged - selected)) & staged:
        git("restore", "--staged", "--pathspec-from-file=-", "--pathspec-file-nul",
            input=pathspec(unwanted))
    if selected:
        git("add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul",
            input=pathspec(selected))
    staged = paths(git("diff", "--cached", "--name-only", "-z").stdout)
    if staged - selected:
        print("Git index changed while collecting; retrying", flush=True)
        return False
    print(f"FRE_COLLECT staged={len(staged)} excluded={len(excluded)}", flush=True)
    if not staged:
        raise SystemExit("No scoreable changes to commit")
    result = git("commit", f"--author={author}", "-m", message)
    print(result.stdout.decode(errors="replace"), end="", flush=True)
    return True


def main():
    for attempt in range(6):
        try:
            if collect(*sys.argv[1:]):
                return
        except subprocess.CalledProcessError as e:
            detail = (e.stderr or e.stdout).decode(errors="replace")
            if "index.lock" not in detail and "1GB limit" not in detail:
                raise SystemExit(detail) from e
            print(f"FRE_COLLECT retry={attempt + 1}: {detail.splitlines()[0]}", flush=True)
        time.sleep(min(2 ** attempt, 4))
    raise SystemExit("Could not commit scoreable changes after bounded Git retries")


def remote_command(repo_dir, engineer_id, message):
    script = Path(__file__).read_text()
    return (
        "cd " + shlex.quote(repo_dir) + " && python3 -c " + shlex.quote(script)
        + " " + shlex.join((f"{engineer_id} <{engineer_id}@team>", message))
    )


if __name__ == "__main__":
    main()
