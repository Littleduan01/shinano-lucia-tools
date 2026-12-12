"""Capture authored FBX components in the same Blender session as the main export."""

import json
from pathlib import Path


def accessories(objects):
    mesh = objects["Cloth_dress"]
    names = {g.index: g.name for g in mesh.vertex_groups}
    vertices = mesh.data.vertices
    targets = {
        v.index for v in vertices if any(names[g.group] == "Ribbon_B2.L" and g.weight > 0.9 for g in v.groups)
    }
    adj = [set() for _ in vertices]
    for edge in mesh.data.edges:
        i, j = edge.vertices
        adj[i].add(j)
        adj[j].add(i)
    todo = [min(targets)]
    seen = set()
    while todo:
        i = todo.pop()
        if i not in seen:
            seen.add(i)
            todo.extend(adj[i] - seen)
    if len(seen) != 220 or not targets <= seen:
        raise ValueError("Unexpected topology for Ribbon_B2.L")
    tail = objects["Other_tail"]
    ears = objects["Other_ear"]
    if len(ears.data.vertices) != 1784:
        raise ValueError("Unexpected ears")
    right = {
        v.index for v in vertices if any(names[g.group] == "Ribbon_B2.R" and g.weight > 0.9 for g in v.groups)
    }
    todo = [min(right)]
    right_seen = set()
    while todo:
        i = todo.pop()
        if i not in right_seen:
            right_seen.add(i)
            todo.extend(adj[i] - right_seen)
    if len(right_seen) != 220 or not right <= right_seen or right_seen & seen:
        raise ValueError("Unexpected topology for Ribbon_B2.R")
    chain = {g.name for g in tail.vertex_groups if g.name.startswith("Tail")}
    if len(tail.data.vertices) != 410 or chain != {f"Tail{i}" for i in range(1, 9)}:
        raise ValueError("Unexpected Tail1..8 layout")
    return {
        "source_ids": sorted(seen),
        "positions": [list(mesh.matrix_world @ vertices[i].co) for i in sorted(seen)],
        "right": [list(mesh.matrix_world @ vertices[i].co) for i in sorted(right_seen)],
        "ears": [list(ears.matrix_world @ v.co) for v in ears.data.vertices],
        "tail": [list(tail.matrix_world @ v.co) for v in tail.data.vertices],
    }


def write_inputs(directory, objects, components):
    # Keep the pose-space coordinates, FBX connectivity and relevant weights
    # before the adapter collapses vertex groups and merges by material.
    outfit = {}
    for name in ("Cloth_sweater", "Cloth_dress", "Cloth_skirt"):
        obj = objects[name]
        groups = {g.index: g.name for g in obj.vertex_groups}
        vertices = []
        for v in obj.data.vertices:
            weights = {
                groups[g.group]: g.weight
                for g in v.groups
                if g.weight > 1e-5 and groups[g.group].startswith(("Belt", "Skirt"))
            }
            vertices.append([list(obj.matrix_world @ v.co), weights])
        outfit[name] = [vertices, [list(edge.vertices) for edge in obj.data.edges]]
    for name, value in (("accessories.json", components), ("garment.json", outfit)):
        (Path(directory) / name).write_text(json.dumps(value, separators=(",", ":")), encoding="utf-8")
