"""Prepare the two reduced clothing resources using zdd_builder geometry."""
import math
import struct

from shinano_atlas import remap


def ptr(data, at):
    return struct.unpack_from("<Q", data, at)[0] - 0x50000000


def drawable(data):
    return ptr(data, ptr(data, 48))


def prepare(path, near, control, marker_base):
    data = bytearray(path.read_bytes())
    virt = int(path.with_suffix(".zdd.virt").read_text())
    near_group = ptr(near, drawable(near) + 16)
    group = ptr(data, drawable(data) + 16)
    if group != near_group or ptr(data, group + 16) != ptr(near, near_group + 16):
        raise ValueError("Incompatible shader group layout")
    # Both assets come from the same builder. Transfer the tagged constants
    # and the validated external keys, retaining the reduced mesh's pointers.
    for i in range(5):
        ds = ptr(data, ptr(data, group + 16) + 8 * i)
        ns = ptr(near, ptr(near, near_group + 16) + 8 * i)
        dc, nc = ptr(data, ds + 8), ptr(near, ns + 8)
        data[dc + 8:dc + 12] = near[nc + 8:nc + 12]
        if i:
            struct.pack_into("<I", data, dc + 8, marker_base + i)
        for slot in (0, 3, 4, 5, 6):
            dest = ptr(data, ptr(data, ptr(data, ds + 16) + slot * 8) + 48)
            src = ptr(near, ptr(near, ptr(near, ns + 16) + slot * 8) + 48)
            if dest != src or ptr(near, src) != src - 11:
                raise ValueError("Incompatible external reference layout")
            data[dest - 16:dest + 32] = near[src - 16:src + 32]
    report = remap(data, virt, control, reduced=True)
    return data[:virt], data[virt:], report


def add_second_lod(system, graphics, low_system, low_graphics):
    """Copy the low LOD's generated model into the base file's second slot."""
    dr = drawable(system)
    lod = ptr(low_system, drawable(low_system) + 80)
    model_array = ptr(low_system, lod)
    model = ptr(low_system, model_array)
    geometry_array = ptr(low_system, model + 8)
    count = struct.unpack_from("<H", low_system, model + 16)[0]
    system_fields = [lod, model_array, model + 8, model + 24, model + 32, model + 40]
    graphics_fields = []
    for i in range(count):
        at = geometry_array + 8 * i
        geom = ptr(low_system, at)
        vb = ptr(low_system, geom + 8)
        holder = ptr(low_system, geom + 64)
        ib = ptr(low_system, holder)
        system_fields.extend([at, geom + 8, geom + 64, holder, vb + 40, vb + 64, ib + 40])
        graphics_fields.extend([vb + 24, ib + 24])
    start = min(ptr(low_system, at) for at in system_fields)
    end = lod + 32
    delta = len(system) - start
    gfx_delta = len(graphics)
    system.extend(low_system[start:end])
    for at in system_fields:
        target = ptr(low_system, at)
        if not (start <= at < end and start <= target < end):
            raise ValueError("LOD pointer outside generated geometry")
        struct.pack_into("<Q", system, at + delta, 0x50000000 + target + delta)
    for at in graphics_fields:
        pointer = struct.unpack_from("<Q", low_system, at)[0]
        if not 0 <= pointer - 0x60000000 < len(low_graphics):
            raise ValueError("LOD graphics pointer outside source page")
        struct.pack_into("<Q", system, at + delta, pointer + gfx_delta)
    struct.pack_into("<Q", system, dr + 88, 0x50000000 + lod + delta)
    graphics.extend(low_graphics)
    low_dr = drawable(low_system)
    for field, combine in [(48, min), (64, max)]:
        a = struct.unpack_from("<3f", system, dr + field)
        b = struct.unpack_from("<3f", low_system, low_dr + field)
        struct.pack_into("<3f", system, dr + field, *(combine(x, y) for x, y in zip(a, b)))
    center = struct.unpack_from("<4f", system, dr + 32)
    low_center = struct.unpack_from("<4f", low_system, low_dr + 32)
    radius = max(center[3], math.dist(center[:3], low_center[:3]) + low_center[3])
    struct.pack_into("<f", system, dr + 44, radius)
