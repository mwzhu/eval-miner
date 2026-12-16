"""Apply one text mutation to a source file, run the named tests, restore the file. Prints which tests failed."""
import subprocess, sys
from pathlib import Path

def run(path, old, new, tests):
    p = Path(path)
    original = p.read_text()
    assert original.count(old) == 1, (original.count(old), old)
    p.write_text(original.replace(old, new))
    try:
        out = subprocess.run([".venv/bin/python", "-m", "pytest", "-q", "-p", "no:cacheprovider", *tests],
                             capture_output=True, text=True).stdout
    finally:
        p.write_text(original)
    failed = [line.split("::")[-1].split(" ")[0] for line in out.splitlines() if line.startswith("FAILED")]
    tail = [line for line in out.splitlines() if "passed" in line or "failed" in line][-1:]
    print(f"MUTATION {old[:70]!r} -> {new[:50]!r}\n  failed: {failed}\n  {tail}")

if __name__ == "__main__":
    import json
    for spec in json.loads(Path(sys.argv[1]).read_text()):
        run(**spec)
