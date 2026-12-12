import bpy
import mathutils
import json
import os
import sys
from pathlib import Path
from mathutils import Vector, Matrix, Quaternion

sys.path.insert(0, str(Path(__file__).resolve().parent))
import shinano_physics_source

WORKSPACE = Path(os.environ.get("SHINANO_WORKSPACE", Path(__file__).resolve().parents[1]))
ASSETS = Path(os.environ.get("SHINANO_ASSETS", WORKSPACE / "assets/Shinano"))
OUT_DIR = str(WORKSPACE / "exports/shinano")
os.makedirs(OUT_DIR, exist_ok=True)

LUCIA_GLB = str(WORKSPACE / "exports/lucia/lucia.glb")
SHINANO_FBX = str(ASSETS / "FBX/Shinano.fbx")
OUT_GLB = os.path.join(OUT_DIR, "shinano_rigged.glb")
OUT_JSON = os.path.join(OUT_DIR, "shinano_adapt_report.json")


def clear_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def extract_lucia_rig_info():
    clear_scene()
    bpy.ops.import_scene.gltf(filepath=LUCIA_GLB)
    arm = next(o for o in bpy.data.objects if o.type == "ARMATURE")
    mw = arm.matrix_world
    bones = {}
    for b in arm.data.bones:
        bones[b.name] = {
            "head": (mw @ b.head_local).copy(),
            "tail": (mw @ b.tail_local).copy(),
        }
    min_z = float("inf")
    max_z = float("-inf")
    for o in bpy.data.objects:
        if o.type == "MESH":
            omw = o.matrix_world
            for v in o.data.vertices:
                z = (omw @ v.co).z
                if z < min_z:
                    min_z = z
                if z > max_z:
                    max_z = z
    return bones, min_z, max_z


def compute_body_facial_weights(body_obj):
    """Extract per-vertex facial animation weights from Shinano's shape keys + eye vertex groups."""
    mesh = body_obj.data
    mw = body_obj.matrix_world
    sks = mesh.shape_keys.key_blocks if mesh.shape_keys else None
    basis = sks["Basis"].data if sks and "Basis" in sks else None

    def get_vg_weights(name):
        if name not in body_obj.vertex_groups:
            return {}
        gi = body_obj.vertex_groups[name].index
        res = {}
        for v in mesh.vertices:
            for g in v.groups:
                if g.group == gi and g.weight > 0.0:
                    res[v.index] = g.weight
        return res

    left_eye_vg = get_vg_weights("LeftEye")
    right_eye_vg = get_vg_weights("RightEye")
    is_eye_vert = set(left_eye_vg.keys()) | set(right_eye_vg.keys())

    # Collect vertex world coords in basis
    coords = [mw @ (basis[i].co if basis else mesh.vertices[i].co) for i in range(len(mesh.vertices))]

    def sk_deltas(name):
        if not sks or name not in sks:
            return {}
        data = sks[name].data
        out = {}
        for i in range(len(mesh.vertices)):
            d = (mw.to_3x3() @ (data[i].co - basis[i].co))
            if d.length > 1e-4:
                out[i] = d
        return out

    d_eye_l = sk_deltas("eye_close_L")
    d_eye_r = sk_deltas("eye_close_R")
    d_aa = sk_deltas("vrc.v_aa")
    d_oh = sk_deltas("vrc.v_oh")
    d_ih = sk_deltas("vrc.v_ih")
    d_eb_dn_l = sk_deltas("eyebrow_down_L")
    d_eb_dn_r = sk_deltas("eyebrow_down_R")

    # Mouth center Z estimate from vrc.v_aa upper/lower split
    aa_zs = [coords[i].z for i, d in d_aa.items() if d.z < -0.001 and i not in is_eye_vert]
    mouth_z_upper = max(aa_zs) if aa_zs else 1.148

    # Eyelids: upper eyelid/lash vertices move downward (d.z < -0.0015) in eye_close_L/R
    max_lid_l = max((-d.z for i, d in d_eye_l.items() if i not in is_eye_vert and d.z < -0.0015), default=0.01)
    max_lid_r = max((-d.z for i, d in d_eye_r.items() if i not in is_eye_vert and d.z < -0.0015), default=0.01)

    # Jaw / lower lip: downward motion in vrc.v_aa (max ~ 10mm -> scale nicely for GTA's ~10mm bone travel)
    max_jaw = max((-d.z for i, d in d_aa.items() if i not in is_eye_vert and d.z < -0.0008), default=0.01)

    # Upper lip: vertices moving on vrc.v_oh or vrc.v_ih or vrc.v_aa that are ABOVE lower-jaw drop (or upward/forward in mouth zone)
    # Exclude eye verts and stay in mouth region (z < mouth_z_upper + 0.025, z > 1.10)
    upper_lip_candidates = {}
    for i in range(len(mesh.vertices)):
        if i in is_eye_vert:
            continue
        p = coords[i]
        if not (1.115 <= p.z <= 1.170 and abs(p.x) <= 0.042 and p.y <= -0.025):
            continue
        da = d_aa.get(i, Vector())
        do = d_oh.get(i, Vector())
        di = d_ih.get(i, Vector())
        # Lower jaw moves strictly downward in vrc.v_aa
        if da.z < -0.0012:
            continue
        score = max(do.length, di.length, max(0.0, da.z) * 2.0)
        if score > 0.0008:
            upper_lip_candidates[i] = score
    max_ulip = max(upper_lip_candidates.values(), default=0.01)

    max_eb_l = max((d.length for i, d in d_eb_dn_l.items() if i not in is_eye_vert), default=0.01)
    max_eb_r = max((d.length for i, d in d_eb_dn_r.items() if i not in is_eye_vert), default=0.01)

    per_vert = {}
    for i in range(len(mesh.vertices)):
        w = {}
        if i in left_eye_vg and left_eye_vg[i] > 0.5:
            w["FB_L_Eyeball_Roll"] = 1.0
            per_vert[i] = w
            continue
        if i in right_eye_vg and right_eye_vg[i] > 0.5:
            w["FB_R_Eyeball_Roll"] = 1.0
            per_vert[i] = w
            continue

        p = coords[i]
        # Eyelids
        if i in d_eye_l and d_eye_l[i].z < -0.0012:
            w["FB_Retargeting_L_EyeLid"] = min(1.0, (-d_eye_l[i].z / max_lid_l))
        if i in d_eye_r and d_eye_r[i].z < -0.0012:
            w["FB_Retargeting_R_EyeLid"] = min(1.0, (-d_eye_r[i].z / max_lid_r))

        # Lower jaw / lips (from vrc.v_aa)
        if i in d_aa and d_aa[i].z < -0.0008 and p.z <= mouth_z_upper + 0.003:
            mag = min(1.0, (-d_aa[i].z / max_jaw))
            if p.x > 0.009:
                t = min(1.0, (p.x - 0.009) / 0.014)
                w["FB_Retargeting_L_LipLower"] = mag * t
                w["FB_Retargeting_C_LipLower"] = mag * (1.0 - t)
            elif p.x < -0.009:
                t = min(1.0, (-p.x - 0.009) / 0.014)
                w["FB_Retargeting_R_LipLower"] = mag * t
                w["FB_Retargeting_C_LipLower"] = mag * (1.0 - t)
            else:
                w["FB_Retargeting_C_LipLower"] = mag
            # Also blend Jaw gently so LOD3 jaw drives chin smoothly alongside C_LipLower
            c_val = w.pop("FB_Retargeting_C_LipLower", 0.0)
            if c_val > 0.0:
                w["FB_Retargeting_C_LipLower"] = c_val * 0.65
                w["FB_Retargeting_Jaw"] = c_val * 0.35

        # Upper lip
        if i in upper_lip_candidates and "FB_Retargeting_L_EyeLid" not in w and "FB_Retargeting_R_EyeLid" not in w:
            mag = min(1.0, upper_lip_candidates[i] / max_ulip) * 0.85
            if p.x > 0.009:
                t = min(1.0, (p.x - 0.009) / 0.014)
                w["FB_Retargeting_L_LipUpper"] = mag * t
                w["FB_Retargeting_C_LipUpper"] = mag * (1.0 - t)
            elif p.x < -0.009:
                t = min(1.0, (-p.x - 0.009) / 0.014)
                w["FB_Retargeting_R_LipUpper"] = mag * t
                w["FB_Retargeting_C_LipUpper"] = mag * (1.0 - t)
            else:
                w["FB_Retargeting_C_LipUpper"] = mag

        # Eyebrows
        if i in d_eb_dn_l and d_eb_dn_l[i].length > 0.001:
            mag = min(1.0, d_eb_dn_l[i].length / max_eb_l)
            if p.x < 0.036:
                w["FB_Retargeting_L_EyebrowInner"] = mag
            else:
                w["FB_Retargeting_L_EyebrowOuter"] = mag
        if i in d_eb_dn_r and d_eb_dn_r[i].length > 0.001:
            mag = min(1.0, d_eb_dn_r[i].length / max_eb_r)
            if p.x > -0.036:
                w["FB_Retargeting_R_EyebrowInner"] = mag
            else:
                w["FB_Retargeting_R_EyebrowOuter"] = mag

        if w:
            # Cap facial weights sum to <= 1.0 and leave remainder on Head
            tot = sum(w.values())
            if tot > 1.0:
                for k in w:
                    w[k] /= tot
            per_vert[i] = w

    return per_vert


def align_pose_chain(arm_obj, pairs, lucia_bones):
    """Rotate Shinano pose bones sequentially in world space to match Lucia limb directions."""
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="POSE")
    mw = arm_obj.matrix_world
    mw_inv = mw.inverted()

    for s_bone, s_child, l_from, l_to in pairs:
        pb = arm_obj.pose.bones.get(s_bone)
        pb_child = arm_obj.pose.bones.get(s_child) if s_child else None
        if not pb:
            continue
        bpy.context.view_layer.update()
        # Current world vector from pb head to child head (or pb tail if leaf)
        p_head = mw @ pb.head
        if pb_child:
            p_tail = mw @ pb_child.head
        else:
            p_tail = mw @ pb.tail
        cur_vec = (p_tail - p_head)
        if cur_vec.length < 1e-5:
            continue
        cur_vec.normalize()

        tgt_vec = (lucia_bones[l_to]["head"] - lucia_bones[l_from]["head"])
        if tgt_vec.length < 1e-5:
            continue
        tgt_vec.normalize()

        q_world = cur_vec.rotation_difference(tgt_vec)
        # Apply delta rotation in world space via pose bone matrix
        M_world = mw @ pb.matrix
        rot_mat = q_world.to_matrix().to_4x4()
        loc, rot, sca = M_world.decompose()
        new_M_world = Matrix.Translation(loc) @ (q_world @ rot).to_matrix().to_4x4() @ Matrix.Diagonal(sca.to_4d())
        pb.matrix = mw_inv @ new_M_world
        bpy.context.view_layer.update()

    bpy.ops.object.mode_set(mode="OBJECT")


def build_bone_map(shinano_bones):
    """Map all 275 Shinano bone names -> Lucia SKEL_* bone names."""
    exact = {
        "Hips": "SKEL_Pelvis",
        "Spine": "SKEL_Spine1",
        "Chest": "SKEL_Spine4",
        "Neck": "SKEL_Neck1",
        "Head": "SKEL_Head",
        "LeftEye": "FB_L_Eyeball_Roll",
        "RightEye": "FB_R_Eyeball_Roll",
    }
    for side, pfx in [(".L", "SKEL_L_"), (".R", "SKEL_R_")]:
        exact[f"Shoulder{side}"] = f"{pfx}Clavicle"
        exact[f"Upper_arm{side}"] = f"{pfx}UpperArm"
        exact[f"Lower_arm{side}"] = f"{pfx}Forearm"
        exact[f"Hand{side}"] = f"{pfx}Hand"
        exact[f"Upper_arm_support{side}"] = f"{pfx}UpperArm"
        exact[f"Lower_arm_support{side}"] = f"{pfx}Forearm"
        exact[f"Upper_leg{side}"] = f"{pfx}Thigh"
        exact[f"Lower_leg{side}"] = f"{pfx}Calf"
        exact[f"Foot{side}"] = f"{pfx}Foot"
        exact[f"Toe{side}"] = f"{pfx}Toe0"
        exact[f"Butt{side}"] = "SKEL_Pelvis"
        exact[f"Breast_root{side}"] = "SKEL_Spine4"
        exact[f"Breast_1{side}"] = "SKEL_Spine4"
        exact[f"Breast_2{side}"] = "SKEL_Spine4"
        exact[f"Costume_support1{side}"] = f"{pfx}UpperArm"
        exact[f"Costume_support2{side}"] = f"{pfx}Forearm"
        exact[f"Costume_support3{side}"] = f"{pfx}Forearm"

        # Fingers
        exact[f"Thumb Proximal{side}"] = f"{pfx}Finger00"
        exact[f"Thumb Intermediate{side}"] = f"{pfx}Finger01"
        exact[f"Thumb Distal{side}"] = f"{pfx}Finger02"
        for f_name, f_id in [("Index", 1), ("Middle", 2), ("Ring", 3), ("Little", 4)]:
            exact[f"{f_name} Proximal{side}"] = f"{pfx}Finger{f_id}1"
            exact[f"{f_name} Intermediate{side}"] = f"{pfx}Finger{f_id}2"
            exact[f"{f_name} Distal{side}"] = f"{pfx}Finger{f_id}3"

    # Resolve remaining physics/costume/hair bones via ancestor lookup
    resolved = {}
    for name in shinano_bones:
        if name in exact:
            resolved[name] = exact[name]
            continue
        # Special handling for skirt / tail / belt / ribbon / coat / sweater
        if name.startswith("Tail"):
            resolved[name] = "SKEL_Pelvis"
        elif name.startswith(("Hair_", "Ear_")):
            resolved[name] = "SKEL_Head"
        elif name.startswith(("Skirt_", "Hip_")):
            if name.endswith(".L") or "_L" in name:
                resolved[name] = "SKEL_L_Thigh"
            elif name.endswith(".R") or "_R" in name:
                resolved[name] = "SKEL_R_Thigh"
            else:
                resolved[name] = "SKEL_Pelvis"
        elif name.startswith(("Sweater_", "Bust_", "Coat_", "Dress_", "Ribbon_", "Belt")):
            # Walk up parent until mapped
            cur = name
            while cur and cur not in exact:
                cur = shinano_bones[cur]["parent"]
            resolved[name] = exact.get(cur, "SKEL_Spine3")
        else:
            cur = name
            while cur and cur not in exact:
                cur = shinano_bones[cur]["parent"]
            resolved[name] = exact.get(cur, "SKEL_Pelvis")
    return resolved


def main():
    lucia_bones, lucia_min_z, lucia_max_z = extract_lucia_rig_info()
    print(f"Lucia Z range: [{lucia_min_z:.4f}, {lucia_max_z:.4f}], height={lucia_max_z - lucia_min_z:.4f}m")

    clear_scene()
    bpy.ops.import_scene.fbx(filepath=SHINANO_FBX)
    components = shinano_physics_source.accessories(bpy.data.objects)
    s_arm = next(o for o in bpy.data.objects if o.type == "ARMATURE")
    s_meshes = [o for o in bpy.data.objects if o.type == "MESH"]

    # Record Shinano bone parents before editing
    s_bone_parents = {
        b.name: {"parent": b.parent.name if b.parent else None}
        for b in s_arm.data.bones
    }
    bone_map = build_bone_map(s_bone_parents)

    # Step 1: Compute facial weights on Body from shape keys BEFORE removing shape keys
    body_obj = bpy.data.objects["Body"]
    facial_weights = compute_body_facial_weights(body_obj)
    print(f"Extracted facial weights for {len(facial_weights)} Body vertices")

    # Step 2: Pose Shinano into Lucia's A-pose!
    pose_pairs = []
    for sfx, lpfx in [(".L", "SKEL_L_"), (".R", "SKEL_R_")]:
        pose_pairs.extend([
            (f"Upper_arm{sfx}", f"Lower_arm{sfx}", f"{lpfx}UpperArm", f"{lpfx}Forearm"),
            (f"Lower_arm{sfx}", f"Hand{sfx}", f"{lpfx}Forearm", f"{lpfx}Hand"),
            (f"Hand{sfx}", f"Middle Proximal{sfx}", f"{lpfx}Hand", f"{lpfx}Finger21"),
            # Fingers follow natural curled A-pose
            (f"Thumb Proximal{sfx}", f"Thumb Intermediate{sfx}", f"{lpfx}Finger00", f"{lpfx}Finger01"),
            (f"Thumb Intermediate{sfx}", f"Thumb Distal{sfx}", f"{lpfx}Finger01", f"{lpfx}Finger02"),
            (f"Index Proximal{sfx}", f"Index Intermediate{sfx}", f"{lpfx}Finger11", f"{lpfx}Finger12"),
            (f"Index Intermediate{sfx}", f"Index Distal{sfx}", f"{lpfx}Finger12", f"{lpfx}Finger13"),
            (f"Middle Proximal{sfx}", f"Middle Intermediate{sfx}", f"{lpfx}Finger21", f"{lpfx}Finger22"),
            (f"Middle Intermediate{sfx}", f"Middle Distal{sfx}", f"{lpfx}Finger22", f"{lpfx}Finger23"),
            (f"Ring Proximal{sfx}", f"Ring Intermediate{sfx}", f"{lpfx}Finger31", f"{lpfx}Finger32"),
            (f"Ring Intermediate{sfx}", f"Ring Distal{sfx}", f"{lpfx}Finger32", f"{lpfx}Finger33"),
            (f"Little Proximal{sfx}", f"Little Intermediate{sfx}", f"{lpfx}Finger41", f"{lpfx}Finger42"),
            (f"Little Intermediate{sfx}", f"Little Distal{sfx}", f"{lpfx}Finger42", f"{lpfx}Finger43"),
            (f"Upper_leg{sfx}", f"Lower_leg{sfx}", f"{lpfx}Thigh", f"{lpfx}Calf"),
            (f"Lower_leg{sfx}", f"Foot{sfx}", f"{lpfx}Calf", f"{lpfx}Foot"),
            (f"Foot{sfx}", f"Toe{sfx}", f"{lpfx}Foot", f"{lpfx}Toe0"),
        ])
    align_pose_chain(s_arm, pose_pairs, lucia_bones)

    # Step 3: Remove shape keys & apply Armature modifier on all Shinano meshes
    bpy.context.view_layer.objects.active = None
    for obj in s_meshes:
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        if obj.data.shape_keys:
            # Remove all shape keys cleanly keeping Basis
            for kb in reversed(list(obj.data.shape_keys.key_blocks)):
                obj.shape_key_remove(kb)
        for mod in list(obj.modifiers):
            if mod.type == "ARMATURE":
                bpy.ops.object.modifier_apply(modifier=mod.name)

    shinano_physics_source.write_inputs(OUT_DIR, bpy.data.objects, components)

    # Step 4: Global scale & align Shinano meshes so soles touch lucia_min_z and eyes/hips align nicely
    # Measure current min_z and eye/pelvis centers
    all_pts_z = []
    for obj in s_meshes:
        omw = obj.matrix_world
        all_pts_z.extend((omw @ v.co).z for v in obj.data.vertices)
    s_min_z = min(all_pts_z)
    # Compute scale matching eye height (LeftEye bone Z=1.186 -> 0.6027, floor 0.0 -> -1.052 => scale ~ 1.395)
    # Or match Hips/Eyes cleanly: 1.385 puts eyes right around 0.60 and soles at -1.052
    s_eye_z = 1.186
    scale = (lucia_bones["FB_L_Eyeball_Roll"]["head"].z - lucia_min_z) / (s_eye_z - s_min_z)
    # Center X=0, match Y so LeftEye Y (~ -0.034*scale) shifts slightly toward Lucia eye/head center
    s_hips_y = -0.01641
    offset = Vector((0.0, -s_hips_y * scale, lucia_min_z - s_min_z * scale))
    print(f"Applying uniform scale={scale:.5f}, offset={[round(x,5) for x in offset]}")

    # Save the posed source and target pivots in the same space as the baked mesh.
    hand_pivots = {}
    for bone in s_arm.pose.bones:
        if not bone.name.startswith(("Hand.", "Lower_arm.", "Thumb ", "Index ", "Middle ", "Ring ", "Little ")):
            continue
        target = bone_map[bone.name]
        source_head = (s_arm.matrix_world @ bone.head) * scale + offset
        hand_pivots[target] = {
            "source": [round(value, 7) for value in source_head],
            "target": [round(value, 7) for value in lucia_bones[target]["head"]],
        }

    for obj in s_meshes:
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        # Apply existing object transforms first
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
        # Transform vertices directly to final RAGE model space
        for v in obj.data.vertices:
            v.co = v.co * scale + offset
        obj.data.update()

    # Delete Shinano armature
    bpy.data.objects.remove(s_arm, do_unlink=True)

    # Step 5: Remap vertex groups on every Shinano mesh to Lucia's bone names (+ Body facial weights!)
    bone_counts_used = {}
    for obj in s_meshes:
        old_names = {g.index: g.name for g in obj.vertex_groups}
        new_weights = {}  # vidx -> dict[target_bone, float]
        is_body = (obj.name == "Body")
        for v in obj.data.vertices:
            acc = {}
            if is_body and v.index in facial_weights:
                fw = facial_weights[v.index]
                for bn, wt in fw.items():
                    acc[bn] = acc.get(bn, 0.0) + wt
                rem = max(0.0, 1.0 - sum(fw.values()))
                if rem > 1e-4:
                    acc["SKEL_Head"] = acc.get("SKEL_Head", 0.0) + rem
            else:
                for g in v.groups:
                    src_name = old_names.get(g.group)
                    if not src_name or g.weight <= 1e-5:
                        continue
                    dst_name = bone_map.get(src_name, "SKEL_Pelvis")
                    acc[dst_name] = acc.get(dst_name, 0.0) + g.weight
                if not acc:
                    acc["SKEL_Pelvis"] = 1.0

            # Keep top 8 influences, normalize
            items = sorted(((bn, wt) for bn, wt in acc.items() if wt > 1e-5), key=lambda x: -x[1])[:8]
            s = sum(wt for _, wt in items)
            if s > 0:
                items = [(bn, wt / s) for bn, wt in items]
            else:
                items = [("SKEL_Pelvis", 1.0)]
            new_weights[v.index] = items
            for bn, _ in items:
                bone_counts_used[bn] = bone_counts_used.get(bn, 0) + 1

        obj.vertex_groups.clear()
        vg_cache = {}
        for vi, items in new_weights.items():
            for bn, wt in items:
                vg = vg_cache.get(bn)
                if vg is None:
                    vg = obj.vertex_groups.new(name=bn)
                    vg_cache[bn] = vg
                vg.add([vi], wt, "REPLACE")

    # Step 6: Merge meshes by material so we have clean <=36k-vertex parts, and bind to Lucia's Armature!
    # Re-import Lucia's Armature (without Lucia's meshes)
    pre_objs = set(bpy.data.objects.keys())
    bpy.ops.import_scene.gltf(filepath=LUCIA_GLB)
    lucia_arm = None
    for o_name in list(bpy.data.objects.keys()):
        if o_name not in pre_objs:
            o = bpy.data.objects[o_name]
            if o.type == "ARMATURE":
                lucia_arm = o
            else:
                bpy.data.objects.remove(o, do_unlink=True)

    # Resolve the model textures from the local asset directory.
    tex_map = {
        "Shinano_face": str(ASSETS / "PNG/Shinano_face.png"),
        "Shinano_face_alpha": str(ASSETS / "PNG/Shinano_face.png"),
        "Shinano_body": str(ASSETS / "PNG/Shinano_body.png"),
        "Shinano_costume": str(ASSETS / "PNG/Shinano_costume.png"),
        "Shinano_hair": str(ASSETS / "PNG/Shinano_hair.png"),
    }
    norm_map = {
        "Shinano_costume": str(ASSETS / "PNG/Shinano_costume_normal.png"),
        "Shinano_hair": str(ASSETS / "PNG/Shinano_hair_normal.png"),
    }
    img_cache = {}
    for m_name, t_path in tex_map.items():
        mat = bpy.data.materials.get(m_name)
        if not mat:
            continue
        mat.use_nodes = True
        nt = mat.node_tree
        nt.nodes.clear()
        out_n = nt.nodes.new("ShaderNodeOutputMaterial")
        bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
        nt.links.new(bsdf.outputs["BSDF"], out_n.inputs["Surface"])
        if t_path not in img_cache:
            img_cache[t_path] = bpy.data.images.load(t_path, check_existing=True)
        tex_n = nt.nodes.new("ShaderNodeTexImage")
        tex_n.image = img_cache[t_path]
        nt.links.new(tex_n.outputs["Color"], bsdf.inputs["Base Color"])
        if "alpha" in m_name:
            nt.links.new(tex_n.outputs["Alpha"], bsdf.inputs["Alpha"])
            mat.blend_method = "CLIP" if hasattr(mat, "blend_method") else "CLIP"
        if m_name in norm_map:
            n_path = norm_map[m_name]
            if n_path not in img_cache:
                img_cache[n_path] = bpy.data.images.load(n_path, check_existing=True)
                img_cache[n_path].colorspace_settings.name = "Non-Color"
            ntex = nt.nodes.new("ShaderNodeTexImage")
            ntex.image = img_cache[n_path]
            nmap = nt.nodes.new("ShaderNodeNormalMap")
            nt.links.new(ntex.outputs["Color"], nmap.inputs["Color"])
            nt.links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])

    # Separate Body by material (Shinano_face vs Shinano_face_alpha), and group meshes by material
    bpy.ops.object.select_all(action="DESELECT")
    body_obj.select_set(True)
    bpy.context.view_layer.objects.active = body_obj
    bpy.ops.mesh.separate(type="MATERIAL")
    s_meshes = [o for o in bpy.data.objects if o.type == "MESH"]

    by_mat = {}
    for o in s_meshes:
        mname = o.data.materials[0].name if o.data.materials else "default"
        by_mat.setdefault(mname, []).append(o)

    final_meshes = []
    for mname, objs in sorted(by_mat.items()):
        bpy.ops.object.select_all(action="DESELECT")
        for o in objs:
            o.select_set(True)
        bpy.context.view_layer.objects.active = objs[0]
        if len(objs) > 1:
            bpy.ops.object.join()
        merged = bpy.context.view_layer.objects.active
        merged.name = f"shinano_{mname}"
        merged.data.name = f"shinano_{mname}"
        # Triangulate cleanly so glTF tangents compute with zero n-gon warnings
        tmod = merged.modifiers.new(name="Triangulate", type="TRIANGULATE")
        tmod.quad_method = "BEAUTY"
        tmod.ngon_method = "BEAUTY"
        bpy.ops.object.modifier_apply(modifier=tmod.name)
        # Parent & attach Armature modifier to Lucia's rig
        merged.parent = lucia_arm
        mod = merged.modifiers.new(name="Armature", type="ARMATURE")
        mod.object = lucia_arm
        final_meshes.append(merged)

    # Measure final mesh bounds & UV ranges
    stats = []
    for o in final_meshes:
        zs = [v.co.z for v in o.data.vertices]
        xs = [v.co.x for v in o.data.vertices]
        ys = [v.co.y for v in o.data.vertices]
        uv_layer = o.data.uv_layers.active.data if o.data.uv_layers.active else []
        uvs = [d.uv for d in uv_layer]
        min_u = min((u.x for u in uvs), default=0.0)
        max_u = max((u.x for u in uvs), default=0.0)
        min_v = min((u.y for u in uvs), default=0.0)
        max_v = max((u.y for u in uvs), default=0.0)
        stats.append({
            "name": o.name,
            "verts": len(o.data.vertices),
            "tris": sum(max(0, len(p.vertices) - 2) for p in o.data.polygons),
            "vgroups": [g.name for g in o.vertex_groups],
            "bounds_min": [round(min(xs), 4), round(min(ys), 4), round(min(zs), 4)],
            "bounds_max": [round(max(xs), 4), round(max(ys), 4), round(max(zs), 4)],
            "uv_range": [round(min_u, 4), round(min_v, 4), round(max_u, 4), round(max_v, 4)],
        })

    # Export GLB cleanly
    bpy.ops.object.select_all(action="DESELECT")
    lucia_arm.select_set(True)
    for o in final_meshes:
        o.select_set(True)
    bpy.context.view_layer.objects.active = lucia_arm
    bpy.ops.export_scene.gltf(
        filepath=OUT_GLB,
        use_selection=True,
        export_format="GLB",
        export_apply=False,
        export_texcoords=True,
        export_normals=True,
        export_tangents=True,
        export_skins=True,
        export_all_influences=True,
        export_def_bones=False,
        export_animations=False,
        export_yup=True,
    )

    report = {
        "scale": scale,
        "offset": [offset.x, offset.y, offset.z],
        "lucia_z": [lucia_min_z, lucia_max_z],
        "meshes": stats,
        "bones_used": sorted(bone_counts_used.items(), key=lambda x: -x[1]),
    }
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    with open(os.path.join(OUT_DIR, "hand_bind_pivots.json"), "w", encoding="utf-8") as f:
        json.dump(hand_pivots, f, indent=2)
        f.write("\n")
    print(f"Exported {OUT_GLB} ({os.path.getsize(OUT_GLB) // 1024} KB), meshes={len(final_meshes)}")


if __name__ == "__main__":
    main()
