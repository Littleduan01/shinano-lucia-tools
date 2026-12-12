"""Store each complete clothing layer in one independent native geometry."""

import struct

import numpy as np

from .drawable import GFX, SYS, Geometry, align, meshlets, put, vertices
from .fabric import require, sys_ptr


def emit(system, data, virt, shader, bundle, sizes):
    pos, tri, streams, _ = bundle
    template = Geometry(data, virt, 7)
    require(not template.live.any(), "need the vacant last geometry")
    m = template.model
    del template.words
    n = len(sizes) + 8
    require(5368 + sum(sizes) == len(pos) and n == 11, "unexpected split layout")

    def alloc(raw):
        align(system)
        start = len(system)
        system.extend(raw)
        return start

    def ptr(offset):
        return sys_ptr(system, offset)

    geom_ptrs = bytearray(system[ptr(m + 8) : ptr(m + 8) + 7 * 8])
    bounds = bytearray(system[ptr(m + 24) : ptr(m + 24) + 8 * 32])
    materials = bytearray(system[ptr(m + 32) : ptr(m + 32) + 14])
    start = 0
    for length in [5368] + sizes:
        end = start + length
        chosen = (tri >= start) & (tri < end)
        require(np.all(chosen.any(1) == chosen.all(1)), "split boundary cuts a triangle")
        t = tri[chosen.all(1)] - start
        p = pos[start:end]
        # All pointer-bearing objects get their own storage for runtime fixups.
        ge = alloc(system[template.geom : template.geom + 0x50])
        fmt = alloc(system[template.fmt : template.fmt + 320])
        holder = alloc(bytes(32))
        put(system, ge + 64, "Q", holder + SYS)
        vb = vertices(system, fmt, p, {k: v[start:end] for k, v in streams.items()})
        ib, count = meshlets(p, t, margin=0.22)
        put(system, holder + 8, "Q", count)
        for where, source, blob in ((ge + 8, template.vb, vb), (holder, template.ib, ib)):
            head = alloc(system[source : source + 80])
            aux = alloc(system[ptr(source + 40) : ptr(source + 40) + 32])
            put(system, where, "Q", head + SYS)
            put(system, head + 40, "Q", aux + SYS)
            if source == template.vb:
                put(system, head + 64, "Q", fmt + SYS)
            else:
                put(system, head + 64, "Q", 0)
            align(data)
            put(system, head + 24, "Q", GFX + len(data) - virt)
            put(system, head + 8, "I", len(blob) // 4)
            data.extend(blob)
        geom_ptrs.extend(struct.pack("<Q", SYS + ge))
        materials.extend(struct.pack("<H", shader))
        bounds.extend(struct.pack("<3f4x3f4x", *(p.min(0) - 0.22), *(p.max(0) + 0.22)))
        start = end
    put(system, m + 8, "Q", alloc(geom_ptrs) + SYS)
    put(system, m + 24, "Q", alloc(bounds) + SYS)
    put(system, m + 32, "Q", alloc(materials) + SYS)
    put(system, m + 16, "HH", n, n)
    put(system, m + 22, "H", n)
    put(system, m + 53, "BH", 2 * n + 1, n)
    align(system)


class MotionParts:
    """Join each draw's decoded vertices and indices in memory for validation."""

    def __init__(self, model, virt):
        first = Geometry(model, virt, 7)
        count = struct.unpack_from("<H", model, first.model + 16)[0]
        require(count in (8, 11), "bad draw count")
        self.parts = [first] + [Geometry(model, virt, i) for i in range(8, count)]
        self.n = sum(g.n for g in self.parts)
        bases = np.cumsum([0] + [g.n for g in self.parts[:-1]])
        self.tri = np.vstack([g.tri + base for g, base in zip(self.parts, bases)])
        self.live = np.concatenate([g.live for g in self.parts])
        self.step = np.vstack(
            [np.tile(np.frombuffer(model, "<f4", 3, g.base + 112), (g.n, 1)) for g in self.parts]
        )

    def positions(self):
        return np.vstack([g.positions() for g in self.parts])

    def stream(self, k, dtype="u1"):
        return np.vstack([g.stream(k, dtype) for g in self.parts])
