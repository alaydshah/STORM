"""Keep incomplete CPU draft checkpoints out of scheduler readiness."""
import ast
from pathlib import Path
import sys


def update(path, changes):
    source = path.read_text()
    for before, after in changes:
        if source.count(after) == 1:
            continue
        if source.count(before) != 1:
            raise ValueError(f"Unexpected serving overlay in {path}")
        source = source.replace(before, after)
    ast.parse(source)
    path.write_text(source)


overlay = Path(sys.argv[1])
update(overlay / "cpu_storage.py", (
    (
        "        if packed_draft_max_tokens:\n",
        "        self._require_paired_draft = bool(packed_draft_max_tokens)\n"
        "        if packed_draft_max_tokens:\n",
    ),
    (
        "    def _publish(self, page, checkpoint, descriptor, ema=None):\n"
        "        lease = self.cache.publish_and_acquire(page, checkpoint, ema)\n",
        "    def _publish(self, page, checkpoint, descriptor, ema=None):\n"
        "        if self._require_paired_draft:\n"
        "            drafts = self._draft_pages(page.snapshot())\n"
        "            if (not drafts or drafts[-1].key != descriptor.key\n"
        "                    or bundle_metadata(drafts[-1].data).get(\"next_token_id\") is None):\n"
        "                logger.warning(\"Skipping CPU history without a paired draft: %s\",\n"
        "                               descriptor.entry_id)\n"
        "                return None\n"
        "        lease = self.cache.publish_and_acquire(page, checkpoint, ema)\n",
    ),
))
update(overlay / "connector.py", (
    (
        "                    successor = self._cpu_storage.draft_successor(job.descriptor)\n"
        "                    if successor is None:\n"
        "                        raise ValueError(\"CPU publication has no paired draft checkpoint\")\n",
        "                    successor = self._cpu_storage.draft_successor(job.descriptor)\n"
        "                    if successor is None:\n"
        "                        logger.warning(\"CPU draft checkpoint unavailable at completion: %s\",\n"
        "                                       job.descriptor.entry_id)\n"
        "                        self._cpu_storage.retire_cpu(job.descriptor)\n"
        "                        finished.add(job.request_id)\n"
        "                        continue\n",
    ),
    (
        "                    successor = self._cpu_storage.draft_successor(descriptor)\n"
        "                    if successor is None:\n"
        "                        raise ValueError(\"CPU publication has no paired draft checkpoint\")\n",
        "                    successor = self._cpu_storage.draft_successor(descriptor)\n"
        "                    if successor is None:\n"
        "                        logger.warning(\"CPU draft checkpoint unavailable at completion: %s\",\n"
        "                                       descriptor.entry_id)\n"
        "                        self._cpu_storage.retire_cpu(descriptor)\n"
        "                        continue\n",
    ),
))
