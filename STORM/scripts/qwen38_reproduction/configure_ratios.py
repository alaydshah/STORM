"""Create Commit0 launchers using the PaperBench ratio sweep's bank policy."""
from pathlib import Path
import re
import sys

stage = Path(sys.argv[1])
original = (stage / "launch_pr8.py").read_text()
for ratio in (6, 10):
    source, count = re.subn(
        r"\bresearch_target_ratio=8,", f"research_target_ratio={ratio},", original
    )
    if count != 1:
        raise ValueError("Expected one R8 launcher ratio in the PaperBench configuration")
    launcher = stage / f"launch_r{ratio}.py"
    compile(source, str(launcher), "exec")
    launcher.write_text(source)
    print(f"Commit0 R{ratio}: verified launcher bank ratio {ratio}")
