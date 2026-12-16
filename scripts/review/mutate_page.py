"""Copy the page folder, apply one text change to one page file, run the page checks on the copy. Prints which checks failed.

A change names its file with "file". With no name the file is app.js.

Usage, from the repository root: python scripts/review/mutate_page.py scripts/review/mutations_page.json <empty work folder>
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

src = Path("src/evalminer/workbench/static")
work = Path(sys.argv[2])
specs = json.loads(Path(sys.argv[1]).read_text())
survived = 0
for spec in specs:
    shutil.rmtree(work, ignore_errors=True)
    shutil.copytree(src, work)
    page = work / spec.get("file", "app.js")
    text = page.read_text()
    assert text.count(spec["old"]) == 1, (text.count(spec["old"]), spec["old"])
    page.write_text(text.replace(spec["old"], spec["new"]))
    run = subprocess.run(["node", "tests/studio/page/check.mjs", "--static", str(work)], capture_output=True, text=True)
    out = run.stdout.splitlines()
    failed = [line[6:] for line in out if line.startswith("FAIL")]
    # Checks that stopped before their last line did not pass either.
    survived += run.returncode == 0
    print(f"MUTATION {page.name} {spec['old'][:60]!r} -> {spec['new'][:50]!r}\n  failed: {failed}\n  {out[-1] if out else run.stderr.strip()[-200:]}")
print(f"{len(specs) - survived} of {len(specs)} mutations caught, {survived} survived")
