"""Recover the authored near-LOD facial skin and fit the hand bind pose to Lucia."""
import json
import struct

import numpy as np

from shinano_lods import ptr, drawable


def bone_hash(name):
    value = 0
    for byte in name.lower().encode("ascii"):
        value = (value + byte) & 0xffffffff
        value = (value + (value << 10)) & 0xffffffff
        value ^= value >> 6
    value = (value + (value << 3)) & 0xffffffff
    value ^= value >> 11
    return (value + (value << 15)) & 0xffffffff


def source_face(glb_path):
    raw = glb_path.read_bytes()
    length = struct.unpack_from("<I", raw, 12)[0]
    doc = json.loads(raw[20:20 + length])

    def read(index):
        acc = doc["accessors"][index]
        view = doc["bufferViews"][acc["bufferView"]]
        dtype = np.dtype({5121: "u1", 5123: "<u2", 5125: "<u4", 5126: "<f4"}[acc["componentType"]])
        width = {"SCALAR": 1, "VEC3": 3, "VEC4": 4}[acc["type"]]
        start = 28 + length + view.get("byteOffset", 0) + acc.get("byteOffset", 0)
        return np.ndarray((acc["count"], width), dtype, raw, start,
                          (view.get("byteStride", width * dtype.itemsize), dtype.itemsize))

    node, = [n for n in doc["nodes"] if "skin" in n and
             doc["meshes"][n["mesh"]]["name"] == "shinano_Shinano_face"]
    prim, = doc["meshes"][node["mesh"]]["primitives"]
    # zdd_builder assigns vertex IDs by first occurrence in each triangle slice.
    ids = list(dict.fromkeys(read(prim["indices"]).ravel()))
    attrs = prim["attributes"]
    joints = np.column_stack([read(attrs[k])[ids] for k in ("JOINTS_0", "JOINTS_1")])
    weights = np.column_stack([read(attrs[k])[ids] for k in ("WEIGHTS_0", "WEIGHTS_1")])
    if np.any(weights < 0) or not np.allclose(weights.sum(axis=1), 1, atol=1e-5):
        raise ValueError("Invalid authored facial weights")
    quantized = np.rint(weights * 255).astype(np.int16)
    quantized[np.arange(len(ids)), weights.argmax(axis=1)] += 255 - quantized.sum(axis=1)
    names = [doc["nodes"][i]["name"] for i in doc["skins"][node["skin"]]["joints"]]
    hashes = np.array([bone_hash(n) for n in names], dtype="<u4")
    return read(attrs["POSITION"])[ids][:, [0, 2, 1]] * [1, -1, 1], hashes[joints], quantized.astype("u1")


def hand_offsets(points, joint_hashes, weights, pivots):
    delta = np.zeros_like(points)
    for name, pair in pivots.items():
        influence = np.sum(weights * (joint_hashes == bone_hash(name)), axis=1) / 255.0
        if not influence.any():
            continue
        source = np.array(pair["source"])
        target = np.array(pair["target"])
        if name.endswith("Forearm"):
            # Blend the wrist translation down the sleeve while pinning the elbow.
            wrist = pivots[name.replace("Forearm", "Hand")]
            axis = np.array(wrist["source"]) - source
            along = np.clip((points - source) @ axis / (axis @ axis), 0.0, 1.0)
            influence *= along * along * (3 - 2 * along)
            target, source = np.array(wrist["target"]), np.array(wrist["source"])
        delta += influence[:, None] * (target - source)
    return delta


def restore_motion(data, virt, asset_dir):
    """Return the new system size and per-geometry bind offsets for fit()."""
    face_pos, face_hashes, face_weights = source_face(asset_dir / "shinano_rigged.glb")
    pivots = json.loads((asset_dir / "hand_bind_pivots.json").read_text())
    model = ptr(data, ptr(data, ptr(data, drawable(data) + 80)))
    n_geom, _, n_old = struct.unpack_from("<3H", data, model + 16)
    old = np.frombuffer(data, "<u4", n_old, ptr(data, model + 40)).copy()
    palette = np.union1d(old, face_hashes[face_weights > 0]).astype("<u4")
    if len(palette) > 255 or n_geom != 8 or virt % 16:
        raise ValueError("Unsupported near drawable layout")
    new_indices = np.searchsorted(palette, old).astype("u1")
    offsets = {}
    face_count = 0
    for i in range(n_geom):
        material = struct.unpack_from("<H", data, ptr(data, model + 32) + 2*i)[0]
        geom = ptr(data, ptr(data, model + 8) + 8*i)
        vb = ptr(data, geom + 8)
        fmt = ptr(data, vb + 64)
        n = struct.unpack_from("<I", data, fmt + 312)[0] >> 10
        blob = virt + struct.unpack_from("<Q", data, vb + 24)[0] - 0x60000000

        def stream(slot):
            offset = struct.unpack_from("<I", data, fmt + slot*4)[0]
            return np.frombuffer(data, "u1", n*4, blob + offset).reshape(n, 4)

        joints = np.column_stack((stream(20), stream(21)))
        weights = np.column_stack((stream(16), stream(17)))
        if np.any(joints >= n_old) or np.any(weights.sum(axis=1) != 255):
            raise ValueError(f"Invalid skin in geometry {i}")
        if material in (1, 2, 3):
            word = np.frombuffer(data, "<u8", n, blob + 128)
            xyz = np.column_stack((((word >> 16 & 65535) << 8) | (word & 255),
                                   ((word >> 32 & 65535) << 8) | (word >> 8 & 255), word >> 48))
            points = xyz * np.frombuffer(data, "<f4", 3, blob + 112) + np.frombuffer(data, "<f4", 3, blob + 96)
            del word
        if material == 3:
            if points.shape != face_pos.shape or np.max(np.abs(points - face_pos)) > 0.00003:
                raise ValueError("Face vertices do not match the authored primitive in drawable order")
            joints = np.searchsorted(palette, np.where(face_weights > 0, face_hashes, palette[0])).astype("u1")
            stream(16)[:] = face_weights[:, :4]
            stream(17)[:] = face_weights[:, 4:]
            face_count += 1
        else:
            if material in (1, 2):
                offsets[i] = hand_offsets(points, old[joints], weights, pivots)
            joints = new_indices[joints]
        stream(20)[:] = joints[:, :4]
        stream(21)[:] = joints[:, 4:]
        struct.pack_into("<I", data, geom + 44, len(palette))
    if face_count != 1:
        raise ValueError("Expected exactly one visible face geometry")
    # All graphics pointers are relative to the graphics page. Append the new
    # sorted palette to the system page, leaving graphics-relative offsets intact.
    payload = palette.tobytes()
    payload += bytes(-len(payload) % 16)
    data[virt:virt] = payload
    struct.pack_into("<Q", data, model + 40, 0x50000000 + virt)
    struct.pack_into("<H", data, model + 20, len(palette))
    struct.pack_into("<B", data, model + 48, len(palette))
    return virt + len(payload), offsets
