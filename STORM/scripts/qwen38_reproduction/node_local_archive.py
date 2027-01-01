"""Keep the raw submission on the worker node and publish the judge archive."""
import json
from pathlib import Path
import shutil
import tempfile

from filter_judge_archive import clean_archive, filter_archive


def wrap(run_controller):
    def run(args, env, log, cwd, job, run_id, cpus):
        output_dir = Path(next(arg.split("=", 1)[1] for arg in args
                               if arg.startswith("--output_dir=")))
        published = output_dir / "final_submission"
        with tempfile.TemporaryDirectory(prefix=f"{run_id}-", dir="/tmp") as work:
            scratch = Path(work)
            published.symlink_to(scratch, target_is_directory=True)
            try:
                status = run_controller(args, env, log, cwd, job, run_id, cpus)
            finally:
                published.unlink()
            raw = scratch / "submission.tar.gz"
            if status or not raw.is_file():
                return status
            published.mkdir()
            archive = published / raw.name
            if raw.stat().st_size <= 10 * 1024 * 1024:
                shutil.copyfile(raw, archive)
                return status
            filtered = scratch / "size-filtered" / raw.name
            filtered.parent.mkdir()
            try:
                manifest = filter_archive(raw, filtered)
                filtered.with_name("code_dev_archive_manifest.json").write_text(json.dumps(manifest))
                manifest = clean_archive(filtered, archive, scratch)
                archive.with_name("code_dev_archive_manifest.json").write_text(
                    json.dumps(manifest, indent=2) + "\n"
                )
            except Exception:
                recovery = Path(tempfile.mkdtemp(prefix=f"{run_id}-archive-recovery-", dir="/tmp"))
                raw.replace(recovery / raw.name)
                print(f"Raw submission retained on the node at {recovery / raw.name}", flush=True)
                raise
            return status

    return run
