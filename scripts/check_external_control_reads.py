"""Cross-check the external material test against Darner's DirectStorage request log."""
import json
from pathlib import Path

scratch = Path(__file__).resolve().parents[1] / "work" / "scratch"
ranges = json.loads((scratch / "external_control_ranges.json").read_text())
handles = {}
hits = {name: set() for name in ranges}
with (scratch / "external_control_io.log").open(encoding="utf8", errors="replace") as log:
    for line in log:
        fields = line.rstrip().split("\t")
        if fields[0] == "F" and len(fields) == 3:
            handles[fields[1]] = Path(fields[2]).name.lower()
        if fields[0] != "R" or len(fields) != 13 or fields[-1] != "0":
            continue
        offset, length = map(int, fields[4:6])
        for name, (store, start, end) in ranges.items():
            if handles.get(fields[3]) == store and offset < end and offset + length > start:
                hits[name].add((offset, length))
for name, reads in hits.items():
    print(f"{name}: {len(reads)} distinct successful overlapping reads")
