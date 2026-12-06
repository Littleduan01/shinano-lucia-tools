"""Blender batch step: blender -b -P reduce_shinano_lods.py -- SOURCE.glb OUTDIR."""
import sys
from pathlib import Path

import bpy


source, output = map(Path, sys.argv[sys.argv.index("--") + 1:])
output.mkdir(parents=True, exist_ok=True)
for name, ratio in (("middle", 0.48), ("low", 0.18)):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=str(source.resolve()))
    for obj in list(bpy.context.scene.objects):
        if obj.type != "MESH":
            continue
        if "face_alpha" in obj.name or not obj.find_armature():
            bpy.data.objects.remove(obj, do_unlink=True)
            continue
        bpy.context.view_layer.objects.active = obj
        dec = obj.modifiers.new("Streaming LOD", "DECIMATE")
        bpy.ops.object.modifier_move_to_index(modifier=dec.name, index=0)
        dec.ratio = ratio
        dec.use_collapse_triangulate = True
        bpy.ops.object.modifier_apply(modifier=dec.name)
    bpy.ops.export_scene.gltf(
        filepath=str((output / (name + ".glb")).resolve()), export_format="GLB",
        export_animations=False, export_texcoords=True, export_normals=True,
        export_tangents=True, export_skins=True, export_all_influences=True,
        export_materials="NONE", export_def_bones=False,
    )
