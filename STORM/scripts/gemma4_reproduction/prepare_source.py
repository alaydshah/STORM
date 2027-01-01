"""Apply the historical Gemma serving dimensions after the pb182 policy patch."""
from pathlib import Path
import sys

target = sys.argv[1]
for filename, replacements in {
    "agentic_kv/native.py": {"69632": "262144"},
    "agentic_kv/resident.cu": {
        "69632": "262144",
        "append_limit = 24, target = 10": f"append_limit = 24, target = {target}",
    },
    "agentic_kv/publication.h": {"unsigned used[2048]": "unsigned used[8448]", "limit>65536": "limit>270336"},
    "agentic_kv/attention/residency.h": {"return (n*54+99)/100;": "return n;"},
    "serve.py": {
        "parents[3]": "parents[0]",
        '"69632"': '"262144"',
        '"64"': '"16"',
        '"0.48"': '"0.80"',
        '"127.0.0.1"': '"0.0.0.0"',
        '"gemma4",': '"google/gemma-4-26B-A4B-it",',
    },
}.items():
    path = Path(filename)
    text = path.read_text()
    for old, new in replacements.items():
        text = text.replace(old, new)
    if path.suffix == ".py":
        compile(text, str(path), "exec")
    path.write_text(text)
