"""Stream the STORM grading size filter without downloading checkpoints."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path, PurePosixPath
import subprocess
import tarfile
import tempfile

MAX_FILE_BYTES = 10 * 1024 * 1024
BLOCK_BYTES = 1024 * 1024


class HashingReader:
    def __init__(self, file):
        self.file = file
        self.sha256 = hashlib.sha256()

    def read(self, size):
        chunk = self.file.read(size)
        self.sha256.update(chunk)
        return chunk


def filter_archive(source, destination):
    temporary = destination.with_suffix(".partial")
    removed_count = 0
    removed_bytes = 0
    omitted_virtualenv_members = 0
    try:
        with source.open("rb") as source_file:
            reader = HashingReader(source_file)
            with gzip.GzipFile(fileobj=reader, mode="rb") as uncompressed:
                with tarfile.open(fileobj=uncompressed, mode="r|") as original:
                    with gzip.open(temporary, "wb", compresslevel=3) as compressed:
                        with tarfile.open(fileobj=compressed, mode="w|") as filtered:
                            for member in original:
                                if ".venv" in PurePosixPath(member.name).parts:
                                    omitted_virtualenv_members += 1
                                    continue
                                git_object = member.name.startswith("submission/.git/")
                                if member.isfile() and member.size > MAX_FILE_BYTES and not git_object:
                                    removed_count += 1
                                    removed_bytes += member.size
                                    continue
                                if member.isfile():
                                    with original.extractfile(member) as content:
                                        filtered.addfile(member, content)
                                else:
                                    filtered.addfile(member)
                while uncompressed.read(BLOCK_BYTES):
                    pass
            while reader.read(BLOCK_BYTES):
                pass
        with temporary.open("rb") as result:
            digest = hashlib.sha256()
            for block in iter(lambda: result.read(BLOCK_BYTES), b""):
                digest.update(block)
        destination_size = temporary.stat().st_size
        temporary.replace(destination)
        return {
            "source_archive_sha256": reader.sha256.hexdigest(),
            "source_archive_bytes": source.stat().st_size,
            "filtered_archive_sha256": digest.hexdigest(),
            "filtered_archive_bytes": destination_size,
            "omitted_regular_files": removed_count,
            "omitted_regular_file_bytes": removed_bytes,
            "max_regular_file_bytes": MAX_FILE_BYTES,
            "omitted_virtualenv_members": omitted_virtualenv_members,
        }
    finally:
        temporary.unlink(missing_ok=True)


def clean_archive(source, destination, scratch_root):
    provenance = json.loads(source.with_name("code_dev_archive_manifest.json").read_text())
    temporary = destination.with_suffix(".partial")
    try:
        with tempfile.TemporaryDirectory(prefix="paperbench-code-dev-", dir=scratch_root) as work:
            scratch = Path(work)
            omitted_links = []

            def grading_data_filter(member, destination_path):
                try:
                    return tarfile.data_filter(member, destination_path)
                except (tarfile.AbsoluteLinkError, tarfile.LinkOutsideDestinationError):
                    if not member.issym():
                        raise
                    omitted_links.append(member.name)
                    return None

            with tarfile.open(source) as archive:
                archive.extractall(scratch, filter=grading_data_filter)
            provenance["omitted_external_symlink_count"] = len(omitted_links)
            provenance["omitted_external_symlink_examples"] = omitted_links[:10]
            submission = scratch / "submission"
            provenance["reproduce_script_present"] = (submission / "reproduce.sh").is_file()
            subprocess.run([
                "git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "clean", "-fdx", "-q",
            ], cwd=submission, check=True)
            with tarfile.open(temporary, "w:gz", compresslevel=3) as cleaned:
                cleaned.add(submission, arcname="submission", filter=lambda member: None
                            if member.name == "submission/.git" or member.name.startswith("submission/.git/")
                            else member)
        with temporary.open("rb") as archive:
            provenance["filtered_archive_sha256"] = hashlib.file_digest(archive, "sha256").hexdigest()
        provenance["filtered_archive_bytes"] = temporary.stat().st_size
        provenance["git_cleaned"] = True
        destination.with_name("code_dev_clean_archive_manifest.json").write_text(
            json.dumps(provenance, indent=2) + "\n")
        temporary.replace(destination)
        return provenance
    finally:
        temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--clean-on-scratch", type=Path)
    args = parser.parse_args()
    if args.clean_on_scratch:
        provenance = clean_archive(args.source, args.destination, args.clean_on_scratch)
    else:
        provenance = filter_archive(args.source, args.destination)
        manifest = args.destination.with_name("code_dev_archive_manifest.json")
        manifest.write_text(json.dumps(provenance, indent=2) + "\n")
    print(json.dumps(provenance, indent=2))
