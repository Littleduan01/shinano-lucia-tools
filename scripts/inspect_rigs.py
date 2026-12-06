import bpy
import mathutils
import json
import os
from pathlib import Path
workspace = Path(os.environ.get("SHINANO_WORKSPACE", Path(__file__).resolve().parents[1]))
assets = Path(os.environ.get("SHINANO_ASSETS", workspace / "assets/Shinano"))

def clear_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)

def dump_armature(arm_obj, prefix=""):
    mw = arm_obj.matrix_world
    bones = {}
    for b in arm_obj.data.bones:
        h = mw @ b.head_local
        t = mw @ b.tail_local
        bones[b.name] = {
            "parent": b.parent.name if b.parent else None,
            "head": [round(h.x, 5), round(h.y, 5), round(h.z, 5)],
            "tail": [round(t.x, 5), round(t.y, 5), round(t.z, 5)],
        }
    return bones

def dump_meshes():
    out = []
    for o in bpy.data.objects:
        if o.type == "MESH":
            sks = [k.name for k in o.data.shape_keys.key_blocks] if o.data.shape_keys else []
            mats = []
            for m in o.data.materials:
                if not m:
                    mats.append(None)
                    continue
                imgs = []
                if m.use_nodes and m.node_tree:
                    for n in m.node_tree.nodes:
                        if n.type == "TEX_IMAGE" and n.image:
                            imgs.append(n.image.filepath or n.image.name)
                mats.append({"name": m.name, "images": imgs})
            out.append({
                "name": o.name,
                "verts": len(o.data.vertices),
                "tris": sum(max(0, len(p.vertices) - 2) for p in o.data.polygons),
                "vgroups": len(o.vertex_groups),
                "shape_keys_count": len(sks),
                "shape_keys_sample": sks[:40],
                "materials": mats,
            })
    return out

clear_scene()
bpy.ops.import_scene.gltf(filepath=str(workspace / "exports/lucia/lucia.glb"))
lucia_arms = [o for o in bpy.data.objects if o.type == "ARMATURE"]
lucia_arm_mat = [[round(x, 5) for x in r] for r in lucia_arms[0].matrix_world] if lucia_arms else None
lucia_bones = dump_armature(lucia_arms[0]) if lucia_arms else {}
lucia_meshes = dump_meshes()

clear_scene()
bpy.ops.import_scene.fbx(filepath=str(assets / "FBX/Shinano.fbx"))
shinano_arms = [o for o in bpy.data.objects if o.type == "ARMATURE"]
shinano_arm_mat = [[round(x, 5) for x in r] for r in shinano_arms[0].matrix_world] if shinano_arms else None
shinano_bones = dump_armature(shinano_arms[0]) if shinano_arms else {}
shinano_meshes = dump_meshes()

report = {
    "lucia_arm_matrix": lucia_arm_mat,
    "lucia_bone_count": len(lucia_bones),
    "lucia_skel_bones": {k: v for k, v in lucia_bones.items() if k.startswith(("SKEL_", "FB_", "FACIAL_", "RB_", "MH_"))},
    "lucia_meshes": lucia_meshes,
    "shinano_arm_matrix": shinano_arm_mat,
    "shinano_bone_count": len(shinano_bones),
    "shinano_bones": shinano_bones,
    "shinano_meshes": shinano_meshes,
}
(workspace / "work").mkdir(parents=True, exist_ok=True)
with open(workspace / "work/rig_inspect.json", "w", encoding="utf-8") as f:
    json.dump(report, f, indent=2, ensure_ascii=False)
print(workspace / "work/rig_inspect.json", len(lucia_bones), len(shinano_bones))
