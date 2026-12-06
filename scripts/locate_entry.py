"""在 packs.rpf 里定位一个具名 drawable 落在哪个嵌套档案 / 哪个条目。

用法: python scripts/locate_entry.py <drawable_name> [more names...]

依赖:
  work/scratch/packs_ls.txt   vicerpf ls <game>/packs.rpf -l 的输出
  tools/SixNG 的索引          work/index/packs.json（拿条目偏移）
"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.environ.get("SHINANO_WORKSPACE", ROOT)
GAME = os.environ.get("GTA6_GAME_DIR", os.path.join(ROOT, "game"))
VICERPF = os.path.join(ROOT, "tools", "vicerpf", "target", "release", "vicerpf.exe")
SIXNG = os.path.join(ROOT, "tools", "SixNG", "target", "release", "sixng.exe")
PACKS_LS = os.path.join(ROOT, "work", "scratch", "packs_ls.txt")


def load_nested():
    rows = []
    with open(PACKS_LS, encoding="utf-8", errors="replace") as f:
        for line in f:
            p = line.split()
            if len(p) < 6:
                continue
            try:
                size, stored, off = int(p[0]), int(p[1]), int(p[2], 16)
            except ValueError:
                continue
            rows.append((off, stored, p[-1]))
    rows.sort()
    return rows


def find_nested(rows, off):
    for o, st, path in rows:
        if o <= off < o + st:
            return o, path
    return None, None


_ls_cache = {}


def ls_nested(path):
    if path in _ls_cache:
        return _ls_cache[path]
    full = path if os.path.isabs(path) else GAME + "/" + path
    out = subprocess.run([VICERPF, "ls", full, "-l"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    ents = []
    for line in out.splitlines():
        p = line.split()
        if len(p) < 6:
            continue
        try:
            size, stored, off = int(p[0]), int(p[1]), int(p[2], 16)
        except ValueError:
            continue
        ents.append((off, stored, size, p[-1]))
    ents.sort()
    _ls_cache[path] = ents
    return ents


def locate(name):
    out = subprocess.run(
        [SIXNG, "--game", GAME, "--work", os.path.join(ROOT, "work"), "search", name],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    ).stdout
    try:
        hits = json.loads(out).get("hits", [])
    except json.JSONDecodeError:
        return []
    rows = load_nested()
    res = []
    for h in hits:
        if h.get("name") != name:
            continue
        off = h["offset"]
        base, nested = find_nested(rows, off)
        if base is None:
            continue
        ents = ls_nested(nested)
        rel = off - base
        hit = None
        for eo, st, sz, p in ents:
            if eo <= rel < eo + st:
                hit = (p, sz)
                break
        res.append({"name": name, "offset": off, "nested": nested, "rel": rel, "entry": hit})
    return res


if __name__ == "__main__":
    for n in sys.argv[1:]:
        for r in locate(n):
            print(f"{r['name']}\n  packs 偏移 {r['offset']}  嵌套内 {r['rel']} ({r['rel']:#x})\n  {r['nested']}\n  条目 {r['entry']}")
        else:
            pass
