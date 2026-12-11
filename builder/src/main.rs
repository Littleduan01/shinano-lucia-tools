mod tex;
mod ttpfs;

use anyhow::{bail, ensure, Context, Result};
use half::f16;
use serde::Deserialize;
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::path::{Path, PathBuf};

fn joaat(s: &str) -> u32 {
    let mut h: u32 = 0;
    for &b in s.as_bytes() {
        let c = b.to_ascii_lowercase() as u32;
        h = h.wrapping_add(c);
        h = h.wrapping_add(h << 10);
        h ^= h >> 6;
    }
    h = h.wrapping_add(h << 3);
    h ^= h >> 11;
    h = h.wrapping_add(h << 15);
    h
}

/// 64-bit "name64" hash the game uses for archive entry names and for the
/// ttdb texture store keys: MurmurHash3 x64-128, low 64 bits, over the
/// lowercase name without its extension.
fn name64(s: &str) -> u64 {
    const C1: u64 = 0x87c3_7b91_1142_53d5;
    const C2: u64 = 0x4cf5_ad43_2745_937f;
    fn fmix(mut k: u64) -> u64 {
        k ^= k >> 33;
        k = k.wrapping_mul(0xff51_afd7_ed55_8ccd);
        k ^= k >> 33;
        k = k.wrapping_mul(0xc4ce_b9fe_1a85_ec53);
        k ^= k >> 33;
        k
    }
    let data: Vec<u8> = s.bytes().map(|b| b.to_ascii_lowercase()).collect();
    let n = data.len();
    let mut h1: u64 = 0;
    let mut h2: u64 = 0;
    let blocks = n / 16;
    for i in 0..blocks {
        let mut k1 = u64::from_le_bytes(data[i * 16..i * 16 + 8].try_into().unwrap());
        let mut k2 = u64::from_le_bytes(data[i * 16 + 8..i * 16 + 16].try_into().unwrap());
        k1 = k1.wrapping_mul(C1).rotate_left(31).wrapping_mul(C2);
        h1 ^= k1;
        h1 = h1.rotate_left(27).wrapping_add(h2).wrapping_mul(5).wrapping_add(0x52dc_e729);
        k2 = k2.wrapping_mul(C2).rotate_left(33).wrapping_mul(C1);
        h2 ^= k2;
        h2 = h2.rotate_left(31).wrapping_add(h1).wrapping_mul(5).wrapping_add(0x3849_5ab5);
    }
    let tail = &data[blocks * 16..];
    let mut k1: u64 = 0;
    let mut k2: u64 = 0;
    for (i, &b) in tail.iter().enumerate() {
        if i < 8 {
            k1 ^= (b as u64) << (8 * i);
        } else {
            k2 ^= (b as u64) << (8 * (i - 8));
        }
    }
    if tail.len() > 8 {
        h2 ^= k2.wrapping_mul(C2).rotate_left(33).wrapping_mul(C1);
    }
    if !tail.is_empty() {
        h1 ^= k1.wrapping_mul(C1).rotate_left(31).wrapping_mul(C2);
    }
    h1 ^= n as u64;
    h2 ^= n as u64;
    h1 = h1.wrapping_add(h2);
    h2 = h2.wrapping_add(h1);
    h1 = fmix(h1);
    h2 = fmix(h2);
    h1.wrapping_add(h2)
}

#[derive(Deserialize)]
struct GltfDoc {
    nodes: Vec<GltfNode>,
    meshes: Vec<GltfMesh>,
    #[serde(default)]
    skins: Vec<GltfSkin>,
    accessors: Vec<GltfAccessor>,
    #[serde(rename = "bufferViews")]
    buffer_views: Vec<GltfBufferView>,
}

#[derive(Deserialize)]
struct GltfNode {
    #[serde(default)]
    name: String,
    mesh: Option<usize>,
    skin: Option<usize>,
}

#[derive(Deserialize)]
struct GltfSkin {
    joints: Vec<usize>,
}

#[derive(Deserialize)]
struct GltfMesh {
    #[serde(default)]
    name: String,
    primitives: Vec<GltfPrim>,
}

#[derive(Deserialize)]
struct GltfPrim {
    attributes: BTreeMap<String, usize>,
    indices: Option<usize>,
}

#[derive(Deserialize)]
struct GltfAccessor {
    #[serde(rename = "bufferView")]
    buffer_view: Option<usize>,
    #[serde(rename = "byteOffset", default)]
    byte_offset: usize,
    #[serde(rename = "componentType")]
    component_type: u32,
    count: usize,
    #[serde(rename = "type")]
    ty: String,
}

#[derive(Deserialize)]
struct GltfBufferView {
    #[serde(rename = "byteOffset", default)]
    byte_offset: usize,
    #[serde(rename = "byteStride")]
    byte_stride: Option<usize>,
}

struct Glb<'a> {
    doc: GltfDoc,
    bin: &'a [u8],
}

impl<'a> Glb<'a> {
    fn parse(raw: &'a [u8]) -> Result<Self> {
        ensure!(raw.len() >= 20 && &raw[0..4] == b"glTF", "not a GLB file");
        let mut at = 12usize;
        let mut json_bytes: Option<&[u8]> = None;
        let mut bin_bytes: Option<&[u8]> = None;
        while at + 8 <= raw.len() {
            let len = u32::from_le_bytes(raw[at..at + 4].try_into().unwrap()) as usize;
            let ty = &raw[at + 4..at + 8];
            let data = raw.get(at + 8..at + 8 + len).context("truncated GLB chunk")?;
            if ty == b"JSON" {
                json_bytes = Some(data);
            } else if ty == b"BIN\0" {
                bin_bytes = Some(data);
            }
            at += 8 + len;
        }
        let doc: GltfDoc = serde_json::from_slice(json_bytes.context("missing JSON chunk")?)?;
        let bin = bin_bytes.context("missing BIN chunk")?;
        Ok(Self { doc, bin })
    }

    fn elem_slice(&self, acc_idx: usize, elem_idx: usize) -> Result<&[u8]> {
        let acc = self.doc.accessors.get(acc_idx).context("bad accessor")?;
        let bv = self.doc.buffer_views.get(acc.buffer_view.context("no bufferView")?).context("bad bufferView")?;
        let comp_sz = match acc.component_type {
            5120 | 5121 => 1,
            5122 | 5123 => 2,
            5125 | 5126 => 4,
            c => bail!("unsupported componentType {c}"),
        };
        let ncomp = match acc.ty.as_str() {
            "SCALAR" => 1,
            "VEC2" => 2,
            "VEC3" => 3,
            "VEC4" => 4,
            t => bail!("unsupported accessor type {t}"),
        };
        let packed_sz = comp_sz * ncomp;
        let stride = bv.byte_stride.unwrap_or(packed_sz);
        let off = bv.byte_offset + acc.byte_offset + elem_idx * stride;
        self.bin.get(off..off + packed_sz).context("accessor out of range")
    }

    fn read_vec3(&self, acc_idx: usize) -> Result<Vec<[f32; 3]>> {
        let count = self.doc.accessors[acc_idx].count;
        let mut out = Vec::with_capacity(count);
        for i in 0..count {
            let b = self.elem_slice(acc_idx, i)?;
            out.push([
                f32::from_le_bytes(b[0..4].try_into().unwrap()),
                f32::from_le_bytes(b[4..8].try_into().unwrap()),
                f32::from_le_bytes(b[8..12].try_into().unwrap()),
            ]);
        }
        Ok(out)
    }

    fn read_vec4(&self, acc_idx: usize) -> Result<Vec<[f32; 4]>> {
        let acc = &self.doc.accessors[acc_idx];
        let mut out = Vec::with_capacity(acc.count);
        for i in 0..acc.count {
            let b = self.elem_slice(acc_idx, i)?;
            match acc.component_type {
                5126 => out.push([
                    f32::from_le_bytes(b[0..4].try_into().unwrap()),
                    f32::from_le_bytes(b[4..8].try_into().unwrap()),
                    f32::from_le_bytes(b[8..12].try_into().unwrap()),
                    f32::from_le_bytes(b[12..16].try_into().unwrap()),
                ]),
                5121 => out.push([b[0] as f32 / 255.0, b[1] as f32 / 255.0, b[2] as f32 / 255.0, b[3] as f32 / 255.0]),
                5123 => out.push([
                    u16::from_le_bytes([b[0], b[1]]) as f32 / 65535.0,
                    u16::from_le_bytes([b[2], b[3]]) as f32 / 65535.0,
                    u16::from_le_bytes([b[4], b[5]]) as f32 / 65535.0,
                    u16::from_le_bytes([b[6], b[7]]) as f32 / 65535.0,
                ]),
                c => bail!("unsupported VEC4 component {c}"),
            }
        }
        Ok(out)
    }

    fn read_vec2(&self, acc_idx: usize) -> Result<Vec<[f32; 2]>> {
        let count = self.doc.accessors[acc_idx].count;
        let mut out = Vec::with_capacity(count);
        for i in 0..count {
            let b = self.elem_slice(acc_idx, i)?;
            out.push([
                f32::from_le_bytes(b[0..4].try_into().unwrap()),
                f32::from_le_bytes(b[4..8].try_into().unwrap()),
            ]);
        }
        Ok(out)
    }

    fn read_u16x4(&self, acc_idx: usize) -> Result<Vec<[u16; 4]>> {
        let acc = &self.doc.accessors[acc_idx];
        let mut out = Vec::with_capacity(acc.count);
        for i in 0..acc.count {
            let b = self.elem_slice(acc_idx, i)?;
            match acc.component_type {
                5121 => out.push([b[0] as u16, b[1] as u16, b[2] as u16, b[3] as u16]),
                5123 => out.push([
                    u16::from_le_bytes([b[0], b[1]]),
                    u16::from_le_bytes([b[2], b[3]]),
                    u16::from_le_bytes([b[4], b[5]]),
                    u16::from_le_bytes([b[6], b[7]]),
                ]),
                c => bail!("unsupported JOINTS component {c}"),
            }
        }
        Ok(out)
    }

    fn read_indices(&self, acc_idx: usize) -> Result<Vec<u32>> {
        let acc = &self.doc.accessors[acc_idx];
        let mut out = Vec::with_capacity(acc.count);
        for i in 0..acc.count {
            let b = self.elem_slice(acc_idx, i)?;
            let idx = match acc.component_type {
                5121 => b[0] as u32,
                5123 => u16::from_le_bytes([b[0], b[1]]) as u32,
                5125 => u32::from_le_bytes(b[0..4].try_into().unwrap()),
                c => bail!("unsupported index component {c}"),
            };
            out.push(idx);
        }
        Ok(out)
    }
}

struct PartMesh {
    name: String,
    positions: Vec<[f32; 3]>,
    normals: Vec<[f32; 3]>,
    tangents: Vec<[f32; 4]>,
    uvs: Vec<[f32; 2]>,
    influences: Vec<Vec<(u32, f32)>>, // (bone_hash, weight)
    indices: Vec<u32>,
    shader_idx: u16,
}

fn pack_octa_normal(n: [f32; 3]) -> u32 {
    let l1 = n[0].abs() + n[1].abs() + n[2].abs();
    let (nx, ny, nz) = if l1 > 1e-12 { (n[0] / l1, n[1] / l1, n[2] / l1) } else { (0.0, 0.0, 1.0) };
    let (ox, oy) = if nz < 0.0 {
        ((1.0 - ny.abs()) * if nx >= 0.0 { 1.0 } else { -1.0 }, (1.0 - nx.abs()) * if ny >= 0.0 { 1.0 } else { -1.0 })
    } else {
        (nx, ny)
    };
    let ix = ((ox * 0.5 + 0.5) * 1023.0).round().clamp(0.0, 1023.0) as u32;
    let iy = ((oy * 0.5 + 0.5) * 1023.0).round().clamp(0.0, 1023.0) as u32;
    (1u32 << 31) | (512u32 << 20) | (iy << 10) | ix
}

fn pack_tangent(t: [f32; 4]) -> u32 {
    let l = (t[0] * t[0] + t[1] * t[1] + t[2] * t[2]).sqrt().max(1e-12);
    let ix = (((t[0] / l) * 0.5 + 0.5) * 1023.0).round().clamp(0.0, 1023.0) as u32;
    let iy = (((t[1] / l) * 0.5 + 0.5) * 1023.0).round().clamp(0.0, 1023.0) as u32;
    let iz = (((t[2] / l) * 0.5 + 0.5) * 1023.0).round().clamp(0.0, 1023.0) as u32;
    let sign = if t[3] < 0.0 { 3u32 << 30 } else { 0 };
    sign | (iz << 20) | (iy << 10) | ix
}

struct BuiltGeom {
    mesh_blob: Vec<u8>,
    index_blob: Vec<u8>,
    vcount: usize,
    stream_offsets: [(usize, u8, u8); 52], // (off, size, enc)
}

fn build_meshlets(positions: &[[f32; 3]], indices: &[u32]) -> Vec<u8> {
    struct Meshlet {
        tris: Vec<[u8; 3]>,
        verts: Vec<u16>,
        r0: usize,
        t0: usize,
        center: [f32; 3],
        radius: f32,
    }

    let mut meshlets: Vec<Meshlet> = Vec::new();
    let mut cur_verts: Vec<u16> = Vec::new();
    let mut cur_map: HashMap<u16, u8> = HashMap::new();
    let mut cur_tris: Vec<[u8; 3]> = Vec::new();

    let flush = |meshlets: &mut Vec<Meshlet>, verts: &mut Vec<u16>, map: &mut HashMap<u16, u8>, tris: &mut Vec<[u8; 3]>| {
        if tris.is_empty() {
            return;
        }
        let r0 = meshlets.last().map_or(0, |m| m.r0 + m.verts.len());
        let t0 = meshlets.last().map_or(0, |m| m.t0 + m.tris.len());
        let (mut lo, mut hi) = ([f32::MAX; 3], [f32::MIN; 3]);
        for &vi in verts.iter() {
            let p = positions[vi as usize];
            for k in 0..3 {
                lo[k] = lo[k].min(p[k]);
                hi[k] = hi[k].max(p[k]);
            }
        }
        let center = [(lo[0] + hi[0]) * 0.5, (lo[1] + hi[1]) * 0.5, (lo[2] + hi[2]) * 0.5];
        let mut r2 = 0.0f32;
        for &vi in verts.iter() {
            let p = positions[vi as usize];
            let d2 = (p[0] - center[0]).powi(2) + (p[1] - center[1]).powi(2) + (p[2] - center[2]).powi(2);
            r2 = r2.max(d2);
        }
        meshlets.push(Meshlet {
            tris: std::mem::take(tris),
            verts: std::mem::take(verts),
            r0,
            t0,
            center,
            radius: r2.sqrt(),
        });
        map.clear();
    };

    for tri in indices.chunks_exact(3) {
        let (i0, i1, i2) = (tri[0] as u16, tri[1] as u16, tri[2] as u16);
        if i0 == i1 || i1 == i2 || i0 == i2 {
            continue;
        }
        let mut needed = 0usize;
        for v in [i0, i1, i2] {
            if !cur_map.contains_key(&v) {
                needed += 1;
            }
        }
        if cur_tris.len() >= 128 || cur_verts.len() + needed > 64 {
            flush(&mut meshlets, &mut cur_verts, &mut cur_map, &mut cur_tris);
        }
        let mut local = [0u8; 3];
        for (k, v) in [i0, i1, i2].into_iter().enumerate() {
            local[k] = *cur_map.entry(v).or_insert_with(|| {
                let id = cur_verts.len() as u8;
                cur_verts.push(v);
                id
            });
        }
        cur_tris.push(local);
    }
    flush(&mut meshlets, &mut cur_verts, &mut cur_map, &mut cur_tris);

    let nml = meshlets.len();
    let ntri: usize = meshlets.iter().map(|m| m.tris.len()).sum();
    let nref: usize = meshlets.iter().map(|m| m.verts.len()).sum();

    let mut ib = Vec::with_capacity(12 + 16 * nml + 4 * ntri + 2 * nref + 16);
    ib.extend_from_slice(&(0x8000_0000u32 | nml as u32).to_le_bytes());
    ib.extend_from_slice(&(ntri as u32).to_le_bytes());
    ib.extend_from_slice(&(nref as u32).to_le_bytes());

    for m in &meshlets {
        let r_f16 = f16::from_f32((m.radius * 1.05 + 0.02).min(60000.0)).to_bits() as u32 & 0x7fff;
        let w0 = (r_f16 << 16) | (((m.tris.len() - 1) as u32) << 7) | ((m.verts.len() - 1) as u32);
        let w1 = (((m.t0 as u32) & 0xffff) << 16) | ((m.r0 as u32) & 0xffff);
        let x12 = ((2047.5 + m.center[0] * 16.0).round() as i32).clamp(0, 4095) as u32;
        let y12 = ((2047.5 + m.center[1] * 16.0).round() as i32).clamp(0, 4095) as u32;
        let z12 = ((2047.5 + m.center[2] * 16.0).round() as i32).clamp(0, 4095) as u32;
        let w2 = x12 | (y12 << 12);
        let w3 = z12; // cone culling off
        for w in [w0, w1, w2, w3] {
            ib.extend_from_slice(&w.to_le_bytes());
        }
    }
    for (ml_idx, m) in meshlets.iter().enumerate() {
        for &[c0, c1, c2] in &m.tris {
            let w = ((ml_idx as u32) << 21) | ((c2 as u32) << 14) | ((c1 as u32) << 7) | (c0 as u32);
            ib.extend_from_slice(&w.to_le_bytes());
        }
    }
    for m in &meshlets {
        for &v in &m.verts {
            ib.extend_from_slice(&v.to_le_bytes());
        }
    }
    while ib.len() % 16 != 0 {
        ib.push(0);
    }
    ib
}

fn build_geometry(part: &PartMesh, bone_to_local: &HashMap<u32, u16>) -> Result<BuiltGeom> {
    let v = part.positions.len();
    ensure!(v > 0 && v <= 65535, "{} vertex count {} out of u16 range", part.name, v);

    let (mut bmin, mut bmax) = ([f32::MAX; 3], [f32::MIN; 3]);
    for p in &part.positions {
        for k in 0..3 {
            bmin[k] = bmin[k].min(p[k]);
            bmax[k] = bmax[k].max(p[k]);
        }
    }
    let sx = ((bmax[0] - bmin[0]) / 0x00ff_ffff as f32).max(1e-8);
    let sy = ((bmax[1] - bmin[1]) / 0x00ff_ffff as f32).max(1e-8);
    let sz = ((bmax[2] - bmin[2]) / 0xffff as f32).max(1e-6);

    // Offsets in MeshBlob (starts at 0x80, 16-byte aligned streams)
    let align16 = |x: usize| (x + 15) & !15;
    let off_pos = 0x80usize;
    let off_norm = align16(off_pos + 8 * v);
    let off_w0 = align16(off_norm + 4 * v);
    let off_w1 = align16(off_w0 + 4 * v);
    let off_j0 = align16(off_w1 + 4 * v);
    let off_j1 = align16(off_j0 + 4 * v);
    let off_col0 = align16(off_j1 + 4 * v);
    let off_col1 = align16(off_col0 + 4 * v);
    let off_reg = align16(off_col1 + 4 * v);
    let off_uv0 = align16(off_reg + 4 * v);
    let off_uv1 = align16(off_uv0 + 4 * v);
    let off_tan = align16(off_uv1 + 4 * v);
    let blob_len = align16(off_tan + 4 * v);

    let mut blob = vec![0u8; blob_len];
    let put_slot = |blob: &mut [u8], slot: usize, off: usize, fmt: u8| {
        let val = (((off / 2) as u32) << 8) | fmt as u32;
        blob[slot * 4..slot * 4 + 4].copy_from_slice(&val.to_le_bytes());
    };
    put_slot(&mut blob, 0, off_pos, 0x42);
    put_slot(&mut blob, 1, off_col0, 0x26);
    put_slot(&mut blob, 2, off_norm, 0x21);
    put_slot(&mut blob, 3, off_uv0, 0x28);
    put_slot(&mut blob, 4, off_uv1, 0x28);
    put_slot(&mut blob, 6, off_w0, 0x26);
    put_slot(&mut blob, 7, off_w1, 0x26);
    put_slot(&mut blob, 8, off_j0, 0x25);
    put_slot(&mut blob, 9, off_j1, 0x25);
    put_slot(&mut blob, 12, off_col1, 0x26);
    put_slot(&mut blob, 13, off_reg, 0x26);
    put_slot(&mut blob, 19, off_tan, 0x27);

    blob[0x5c..0x60].copy_from_slice(&0x0200u32.to_le_bytes());
    blob[0x60..0x64].copy_from_slice(&bmin[0].to_le_bytes());
    blob[0x64..0x68].copy_from_slice(&bmin[1].to_le_bytes());
    blob[0x68..0x6c].copy_from_slice(&bmin[2].to_le_bytes());
    blob[0x6c..0x70].copy_from_slice(&2u32.to_le_bytes()); // axis_order = 2 (identity)
    blob[0x70..0x74].copy_from_slice(&sx.to_le_bytes());
    blob[0x74..0x78].copy_from_slice(&sy.to_le_bytes());
    blob[0x78..0x7c].copy_from_slice(&sz.to_le_bytes());
    blob[0x7c..0x80].copy_from_slice(&4.0f32.to_le_bytes());

    for i in 0..v {
        let p = part.positions[i];
        let qx = (((p[0] - bmin[0]) / sx).round() as i64).clamp(0, 0x00ff_ffff) as u64;
        let qy = (((p[1] - bmin[1]) / sy).round() as i64).clamp(0, 0x00ff_ffff) as u64;
        let qz = (((p[2] - bmin[2]) / sz).round() as i64).clamp(0, 0xffff) as u64;
        let q = (qz << 48) | ((qy >> 8) << 32) | ((qx >> 8) << 16) | ((qy & 0xff) << 8) | (qx & 0xff);
        blob[off_pos + 8 * i..off_pos + 8 * i + 8].copy_from_slice(&q.to_le_bytes());

        let n_w = pack_octa_normal(part.normals[i]);
        blob[off_norm + 4 * i..off_norm + 4 * i + 4].copy_from_slice(&n_w.to_le_bytes());

        let t_w = pack_tangent(part.tangents[i]);
        blob[off_tan + 4 * i..off_tan + 4 * i + 4].copy_from_slice(&t_w.to_le_bytes());

        blob[off_col0 + 4 * i..off_col0 + 4 * i + 4].copy_from_slice(&[255, 255, 255, 255]);
        blob[off_col1 + 4 * i..off_col1 + 4 * i + 4].copy_from_slice(&[255, 255, 255, 255]);
        blob[off_reg + 4 * i..off_reg + 4 * i + 4].copy_from_slice(&[0, 0, 0, 255]);

        let uv = part.uvs[i];
        let iu = (uv[0] * 8192.0).round().clamp(-32767.0, 32767.0) as i16;
        let iv = (uv[1] * 8192.0).round().clamp(-32767.0, 32767.0) as i16;
        blob[off_uv0 + 4 * i..off_uv0 + 4 * i + 2].copy_from_slice(&iu.to_le_bytes());
        blob[off_uv0 + 4 * i + 2..off_uv0 + 4 * i + 4].copy_from_slice(&iv.to_le_bytes());
        blob[off_uv1 + 4 * i..off_uv1 + 4 * i + 2].copy_from_slice(&iu.to_le_bytes());
        blob[off_uv1 + 4 * i + 2..off_uv1 + 4 * i + 4].copy_from_slice(&iv.to_le_bytes());

        // Quantize up to 8 weights summing to 255
        let inf = &part.influences[i];
        let mut pairs: Vec<(u8, u8)> = Vec::with_capacity(8);
        let sum_f: f32 = inf.iter().map(|x| x.1).sum();
        let mut int_weights = [0u16; 8];
        let mut bone_idxs = [0u8; 8];
        if sum_f > 0.0 && !inf.is_empty() {
            for (k, &(bh, fw)) in inf.iter().take(8).enumerate() {
                bone_idxs[k] = *bone_to_local.get(&bh).with_context(|| format!("missing bone hash {bh:08x}"))? as u8;
                int_weights[k] = ((fw / sum_f) * 255.0).round() as u16;
            }
            let tot: u16 = int_weights.iter().sum();
            let diff = 255i32 - tot as i32;
            int_weights[0] = (int_weights[0] as i32 + diff).clamp(0, 255) as u16;
            for k in 0..8 {
                pairs.push((bone_idxs[k], int_weights[k] as u8));
            }
        } else {
            pairs.push((0, 255));
        }
        while pairs.len() < 8 {
            pairs.push((0, 0));
        }
        for k in 0..4 {
            blob[off_w0 + 4 * i + k] = pairs[k].1;
            blob[off_j0 + 4 * i + k] = pairs[k].0;
            blob[off_w1 + 4 * i + k] = pairs[k + 4].1;
            blob[off_j1 + 4 * i + k] = pairs[k + 4].0;
        }
    }

    let mut decl = [(0x80usize, 0u8, 0u8); 52];
    decl[0] = (off_pos, 8, 0x10);
    decl[4] = (off_norm, 4, 0x29);
    decl[11] = (off_tan, 4, 0x18); // slot 11 tangent in grcVertexFormat
    decl[16] = (off_w0, 4, 0x1c);
    decl[17] = (off_w1, 4, 0x1c);
    decl[20] = (off_j0, 4, 0x1e);
    decl[21] = (off_j1, 4, 0x1e);
    decl[24] = (off_col0, 4, 0x1c);
    decl[25] = (off_col1, 4, 0x1c);
    decl[26] = (off_reg, 4, 0x1c);
    decl[28] = (off_uv0, 4, 0x26);
    decl[29] = (off_uv1, 4, 0x26);

    let index_blob = build_meshlets(&part.positions, &part.indices);
    Ok(BuiltGeom { mesh_blob: blob, index_blob, vcount: v, stream_offsets: decl })
}

struct SysBuf(Vec<u8>);

impl SysBuf {
    fn new() -> Self { Self(vec![0; 0x40]) } // reserve pgDictionary root 0x00..0x40
    fn align(&mut self, a: usize) -> usize {
        let r = (self.0.len() + a - 1) & !(a - 1);
        self.0.resize(r, 0);
        r
    }
    fn alloc(&mut self, size: usize, align: usize) -> usize {
        let o = self.align(align);
        self.0.resize(o + size, 0);
        o
    }
    fn push_bytes(&mut self, b: &[u8], align: usize) -> usize {
        let o = self.align(align);
        self.0.extend_from_slice(b);
        o
    }
    fn put_u16(&mut self, o: usize, v: u16) { self.0[o..o + 2].copy_from_slice(&v.to_le_bytes()); }
    fn put_u32(&mut self, o: usize, v: u32) { self.0[o..o + 4].copy_from_slice(&v.to_le_bytes()); }
    fn put_u64(&mut self, o: usize, v: u64) { self.0[o..o + 8].copy_from_slice(&v.to_le_bytes()); }
    fn put_f32(&mut self, o: usize, v: f32) { self.0[o..o + 4].copy_from_slice(&v.to_le_bytes()); }
    fn put_ptr(&mut self, o: usize, target: usize) { self.put_u64(o, 0x5000_0000 | target as u64); }
    fn put_gfx(&mut self, o: usize, gfx_off: usize) { self.put_u64(o, 0x6000_0000 | gfx_off as u64); }
}

/// 目标人物骨架（ambient_*body，596 骨）里没有眼球 / 眼睑 / 嘴唇 / 眉毛骨：
/// VI 的脸部形变是 head delta（形态键）驱动的，不靠骨骼。
/// Shinano 的 GLB 却把这些部位绑到了 FB_Retargeting_* 上，这些哈希在骨架里
/// 查不到，引擎解析失败 → 顶点被丢到原点，脸上就会拉出尖刺。
/// 这里把它们并到骨架里真实存在的骨上：嘴/下巴 → FB_Jaw，眼/眉 → SKEL_Head。
fn fix_bone_name(name: &str) -> &str {
    if name.contains("Jaw") || name.contains("Lip") || name.contains("Mouth") {
        "FB_Jaw"
    } else if name.contains("Eye") || name.contains("Brow") {
        "SKEL_Head"
    } else {
        name
    }
}

fn load_parts_from_glb(glb_path: &Path) -> Result<(Vec<PartMesh>, Vec<u32>)> {
    let raw = std::fs::read(glb_path).with_context(|| format!("reading {}", glb_path.display()))?;
    let glb = Glb::parse(&raw)?;

    let mut parts = Vec::new();
    let mut all_bones: BTreeSet<u32> = BTreeSet::new();

    for node in &glb.doc.nodes {
        let (Some(mesh_idx), Some(skin_idx)) = (node.mesh, node.skin) else { continue };
        let mesh = &glb.doc.meshes[mesh_idx];
        let skin = &glb.doc.skins[skin_idx];
        let joint_hashes: Vec<u32> = skin.joints.iter().map(|&ni| joaat(fix_bone_name(&glb.doc.nodes[ni].name))).collect();

        // Skip face_alpha overlay cards (tears/blush/stickers) that use broken/unconfigured alpha shader
        if mesh.name.contains("face_alpha") {
            continue;
        }

        // Map mesh name to shader index:
        // 0: body, 1: costume, 2: face, 3: hair
        let shader_idx: u16 = if mesh.name.contains("body") {
            0
        } else if mesh.name.contains("costume") {
            1
        } else if mesh.name.contains("face") {
            2
        } else {
            3
        };

        for prim in &mesh.primitives {
            let pos_raw = glb.read_vec3(*prim.attributes.get("POSITION").context("missing POSITION")?)?;
            let nrm_raw = glb.read_vec3(*prim.attributes.get("NORMAL").context("missing NORMAL")?)?;
            let tan_raw = match prim.attributes.get("TANGENT") {
                Some(&idx) => glb.read_vec4(idx)?,
                None => vec![[1.0, 0.0, 0.0, 1.0]; pos_raw.len()],
            };
            let uvs = match prim.attributes.get("TEXCOORD_0") {
                Some(&idx) => glb.read_vec2(idx)?,
                None => vec![[0.0, 0.0]; pos_raw.len()],
            };
            let j0 = glb.read_u16x4(*prim.attributes.get("JOINTS_0").context("missing JOINTS_0")?)?;
            let w0 = glb.read_vec4(*prim.attributes.get("WEIGHTS_0").context("missing WEIGHTS_0")?)?;
            let j1 = prim.attributes.get("JOINTS_1").map(|&idx| glb.read_u16x4(idx)).transpose()?;
            let w1 = prim.attributes.get("WEIGHTS_1").map(|&idx| glb.read_vec4(idx)).transpose()?;
            let indices = glb.read_indices(prim.indices.context("missing indices")?)?;

            // glTF (+Y up, +Z toward viewer) -> RAGE (+Z up, -Y front): (x, -z, y)
            let to_rage = |v: [f32; 3]| [v[0], -v[2], v[1]];
            let positions: Vec<[f32; 3]> = pos_raw.into_iter().map(to_rage).collect();
            let normals: Vec<[f32; 3]> = nrm_raw.into_iter().map(to_rage).collect();
            let tangents: Vec<[f32; 4]> = tan_raw.into_iter().map(|t| {
                let r = to_rage([t[0], t[1], t[2]]);
                [r[0], r[1], r[2], t[3]]
            }).collect();

            let mut influences = Vec::with_capacity(positions.len());
            for i in 0..positions.len() {
                let mut acc: HashMap<u32, f32> = HashMap::new();
                for k in 0..4 {
                    if w0[i][k] > 1e-4 {
                        let bh = joint_hashes[j0[i][k] as usize];
                        *acc.entry(bh).or_default() += w0[i][k];
                    }
                }
                if let (Some(jj1), Some(ww1)) = (&j1, &w1) {
                    for k in 0..4 {
                        if ww1[i][k] > 1e-4 {
                            let bh = joint_hashes[jj1[i][k] as usize];
                            *acc.entry(bh).or_default() += ww1[i][k];
                        }
                    }
                }
                let mut sorted: Vec<(u32, f32)> = acc.into_iter().collect();
                // Equal skin weights must produce the same packed stream on each run.
                sorted.sort_by(|a, b| b.1.total_cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
                sorted.truncate(8);
                if sorted.is_empty() {
                    sorted.push((joaat("SKEL_Pelvis"), 1.0));
                }
                for &(bh, _) in &sorted {
                    all_bones.insert(bh);
                }
                influences.push(sorted);
            }

            // Split large meshes into chunks of <= 24,000 triangles so each geometry's remap count stays < 65,535.
            const MAX_TRIS_PER_GEOM: usize = 24_000;
            for (chunk_i, tri_chunk) in indices.chunks(MAX_TRIS_PER_GEOM * 3).enumerate() {
                let mut remap: HashMap<u32, u32> = HashMap::new();
                let (mut sub_pos, mut sub_nrm, mut sub_tan, mut sub_uv, mut sub_inf, mut sub_idx) =
                    (Vec::new(), Vec::new(), Vec::new(), Vec::new(), Vec::new(), Vec::with_capacity(tri_chunk.len()));
                for &old_v in tri_chunk {
                    let nv = *remap.entry(old_v).or_insert_with(|| {
                        let idx = sub_pos.len() as u32;
                        sub_pos.push(positions[old_v as usize]);
                        sub_nrm.push(normals[old_v as usize]);
                        sub_tan.push(tangents[old_v as usize]);
                        sub_uv.push(uvs[old_v as usize]);
                        sub_inf.push(influences[old_v as usize].clone());
                        idx
                    });
                    sub_idx.push(nv);
                }
                parts.push(PartMesh {
                    name: format!("{}_{}", mesh.name, chunk_i),
                    positions: sub_pos,
                    normals: sub_nrm,
                    tangents: sub_tan,
                    uvs: sub_uv,
                    influences: sub_inf,
                    indices: sub_idx,
                    shader_idx,
                });
            }
        }
    }

    let bone_palette: Vec<u32> = all_bones.into_iter().collect();
    ensure!(bone_palette.len() <= 255, "bone palette {} exceeds u8 joint stream limit 255", bone_palette.len());
    Ok((parts, bone_palette))
}

// In retail drawable 23e8ca6e9732579b, +0x30 points to the second
// half of this record. The back pointer lands inside the tag word.
fn emit_texture_key(sys: &mut SysBuf, hash64: u64, hash32: u32) -> usize {
    let start = sys.alloc(0x20, 16);
    sys.put_u64(start, 6);
    sys.put_u32(start + 8, hash32);
    sys.put_ptr(start + 16, start + 5);
    sys.put_u64(start + 24, hash64);
    start + 16
}

fn emit_grc_texture(sys: &mut SysBuf, gfx: &mut Vec<u8>, t: &tex::EncodedTexture) -> usize {
    // 4KB align pixel data in GFX
    let rem = gfx.len() % 4096;
    if rem != 0 {
        gfx.resize(gfx.len() + (4096 - rem), 0);
    }
    let gfx_off = gfx.len();
    gfx.extend_from_slice(&t.data);

    let name_rec = emit_texture_key(sys, name64(&t.name), joaat(&t.name));

    let tex_off = sys.alloc(0x70, 16);
    let w8 = (t.elems as u64) | ((t.bpe as u64) << 32) | (8u64 << 48);
    sys.put_u64(tex_off + 0x08, w8);
    sys.put_u64(tex_off + 0x10, 0x980);
    sys.put_gfx(tex_off + 0x18, gfx_off);
    sys.put_ptr(tex_off + 0x28, tex_off + 0x50);
    sys.put_ptr(tex_off + 0x30, name_rec);
    sys.put_u16(tex_off + 0x38, t.width as u16);
    sys.put_u16(tex_off + 0x3a, t.height as u16);
    sys.put_u16(tex_off + 0x3c, 1);
    sys.0[tex_off + 0x3e] = 1; // 2D
    sys.0[tex_off + 0x3f] = t.dxgi as u8;
    sys.0[tex_off + 0x40] = 5; // TILE_4K
    sys.0[tex_off + 0x42] = t.mips as u8;
    sys.put_u32(tex_off + 0x44, 0x0001_0000);
    sys.put_u64(tex_off + 0x48, 0x0000_0002_0000_0000);
    sys.put_u64(tex_off + 0x60, 0xffff_ffff_ffff_0241);
    tex_off
}

/// Preserve the external-only diagnostic layout for comparison with earlier builds.
fn emit_ext_texref(sys: &mut SysBuf, h64: u64, h32: u32) -> usize {
    // vanilla 的 +0x00 一律是「记录前 0x0b 字节」的指针（0x5000_0000 | (rec - 0x0b)），
    // 三段实测样本（原版夹克的 3 个贴图槽）全部如此，没有一个是 0。
    // 但那个位置在 vanilla 里是 3 个 0 字节（读成字符串就是空串）——
    // 直接把指针指到「随便什么前面的字节」会崩（实测 14:32 那次），
    // 所以这里先分配一段清零的填充，把记录放在 +0x10，让 rec-0x0b 落在零区里。
    //   ZDD_TEXREF_NULL=1   写 0（旧行为，用于对照）
    // ⚠️ 实测（14:32）：把 +0x00 写成 rec-0x0b 会让游戏在 `pgDictionary::Place`
    // （darner-image+0x4da6315，int3 断言）崩溃，即使前面补了 0x0b 个零字节也一样。
    // 所以默认回到 0；`ZDD_TEXREF_PREV=1` 才启用那条实验写法。
    let blk = sys.alloc(0x30, 16);
    let rec = blk + 0x10;
    if std::env::var_os("ZDD_TEXREF_PREV").is_some() {
        sys.put_u64(rec, 0x5000_0000 | (rec as u64 - 0x0b));
    } else {
        sys.put_u64(rec, 0);
    }
    sys.put_u64(rec + 0x08, h64);
    sys.put_u64(rec + 0x10, 6);
    sys.put_u64(rec + 0x18, h32 as u64);

    emit_texture_slot(sys, rec)
}

fn emit_texture_slot(sys: &mut SysBuf, rec: usize) -> usize {
    let slot = sys.alloc(0x50, 16);
    sys.put_u64(slot + 0x10, 0x980);
    sys.put_ptr(slot + 0x30, rec);
    sys.put_u64(slot + 0x38, 0x0001_0001_0000_0000);
    sys.put_u64(slot + 0x40, 0x0001_0000_0001_00ff);
    slot
}

fn build_zdd(
    glb_path: &Path,
    member_stem: &str,
    out_zdd: &Path,
    opaque_tpl_zdd: &Path,
    alpha_tpl_zdd: &Path,
    tex_dir: &Path,
    max_tex_dim: u32,
) -> Result<()> {
    let (parts, bone_palette) = load_parts_from_glb(glb_path)?;
    let bone_to_local: HashMap<u32, u16> = bone_palette.iter().enumerate().map(|(i, &h)| (h, i as u16)).collect();
    println!("Loaded {} parts, {} unique palette bones", parts.len(), bone_palette.len());

    // Load template constant buffers & parameter tables
    let op_tpl = std::fs::read(opaque_tpl_zdd)?;
    let op_pt = &op_tpl[0x0040..0x01b0];
    let op_cb = &op_tpl[0x01b0..0x0298];

    let al_tpl = std::fs::read(alpha_tpl_zdd)?;
    let al_pt = &al_tpl[0x0640..0x06a0]; // header + 1 texture slot

    // ZDD_NO_TXD=1 时不生成任何 grcTexture 结构体。它们会留在 sys 页里被引擎遍历，
    // 而 +0x30 的名字指针没被重定位 → AV（实测 read 0x500003c0 崩溃）。
    // 此时也不需要真编码贴图（贴图走 ttdb 存储），只保留名字给 texref 用。
    let no_txd = std::env::var_os("ZDD_NO_TXD").is_some();

    // Encode textures（no_txd 时只留名字，省掉几十秒的 BC7 压缩）
    let load_and_encode = |name: &str, filename: &str, dxgi: u32, dim: u32, alpha_mask: Option<&str>| -> Result<tex::EncodedTexture> {
        if no_txd {
            return Ok(tex::EncodedTexture {
                name: name.to_string(),
                width: 0,
                height: 0,
                mips: 1,
                dxgi,
                bpe: 0,
                elems: 0,
                data: Vec::new(),
            });
        }
        let mut img = tex::load_png_rgba(&tex_dir.join(filename))?;
        if let Some(mpath) = alpha_mask {
            let mask = tex::load_png_rgba(&tex_dir.join(mpath))?;
            tex::apply_alpha_mask(&mut img, &mask);
        }
        img = tex::downscale_to(img, dim);
        println!("  encoding texture {name} ({}x{}, DXGI {dxgi})...", img.w, img.h);
        tex::encode_s4k_texture(name, img, dxgi)
    };

    let t_body = load_and_encode("shinano_body", "Shinano_body.png", 72, max_tex_dim, None)?;
    let t_costume = load_and_encode("shinano_costume", "Shinano_costume.png", 72, max_tex_dim, None)?;
    let t_costume_n = load_and_encode("shinano_costume_n", "Shinano_costume_normal.png", 83, (max_tex_dim / 2).max(512), None)?;
    let t_face = load_and_encode("shinano_face", "Shinano_face.png", 72, max_tex_dim, None)?;
    let t_hair = load_and_encode("shinano_hair", "Shinano_hair.png", 72, max_tex_dim, None)?;
    let t_hair_n = load_and_encode("shinano_hair_n", "Shinano_hair_normal.png", 83, (max_tex_dim / 2).max(512), None)?;

    let make_solid = |name: &str, rgba: [u8; 4], dxgi: u32| -> Result<tex::EncodedTexture> {
        if no_txd {
            return Ok(tex::EncodedTexture {
                name: name.to_string(),
                width: 0,
                height: 0,
                mips: 1,
                dxgi,
                bpe: 0,
                elems: 0,
                data: Vec::new(),
            });
        }
        let mut px = Vec::with_capacity(32 * 32 * 4);
        for _ in 0..(32 * 32) {
            px.extend_from_slice(&rgba);
        }
        tex::encode_s4k_texture(name, tex::RgbaImage { w: 32, h: 32, px }, dxgi)
    };
    let t_flat_spec = make_solid("shinano_flat_spec", [0, 210, 0, 255], 71)?;
    let t_flat_n = make_solid("shinano_flat_n", [128, 128, 255, 255], 83)?;
    let t_white = make_solid("shinano_white", [255, 255, 255, 255], 71)?;

    let mut sys = SysBuf::new();
    let mut gfx: Vec<u8> = Vec::new();

    // ZDD_NO_TXD=1 时不生成 grcTexture 结构体，也不挂内嵌 pgDictionary。
    let (tex_body, tex_costume, tex_costume_n, tex_face, tex_hair, tex_hair_n, tex_flat_spec, tex_flat_n, tex_white) =
        if no_txd {
            (0usize, 0usize, 0usize, 0usize, 0usize, 0usize, 0usize, 0usize, 0usize)
        } else {
            (
                emit_grc_texture(&mut sys, &mut gfx, &t_body),
                emit_grc_texture(&mut sys, &mut gfx, &t_costume),
                emit_grc_texture(&mut sys, &mut gfx, &t_costume_n),
                emit_grc_texture(&mut sys, &mut gfx, &t_face),
                emit_grc_texture(&mut sys, &mut gfx, &t_hair),
                emit_grc_texture(&mut sys, &mut gfx, &t_hair_n),
                emit_grc_texture(&mut sys, &mut gfx, &t_flat_spec),
                emit_grc_texture(&mut sys, &mut gfx, &t_flat_n),
                emit_grc_texture(&mut sys, &mut gfx, &t_white),
            )
        };

    // The embedded dictionary in retail 23e8ca6e9732579b has a null page map.
    let mut txd_items = [
        (joaat(&t_body.name), tex_body),
        (joaat(&t_costume.name), tex_costume),
        (joaat(&t_costume_n.name), tex_costume_n),
        (joaat(&t_face.name), tex_face),
        (joaat(&t_hair.name), tex_hair),
        (joaat(&t_hair_n.name), tex_hair_n),
        (joaat(&t_flat_spec.name), tex_flat_spec),
        (joaat(&t_flat_n.name), tex_flat_n),
        (joaat(&t_white.name), tex_white),
    ];
    txd_items.sort_by_key(|&(h, _)| h);
    let txd_off = if no_txd {
        0usize
    } else {
        let txd_codes = sys.alloc(txd_items.len() * 4, 16);
        let txd_ents = sys.alloc(txd_items.len() * 8, 16);
        for (i, &(h, tex_off)) in txd_items.iter().enumerate() {
            sys.put_u32(txd_codes + i * 4, h);
            sys.put_ptr(txd_ents + i * 8, tex_off);
        }
        let txd_off = sys.alloc(0x40, 16);
        let txd_cnt = ((txd_items.len() as u64) << 16) | (txd_items.len() as u64);
        sys.put_u64(txd_off + 0x18, 1);
        sys.put_ptr(txd_off + 0x20, txd_codes);
        sys.put_u64(txd_off + 0x28, txd_cnt);
        sys.put_ptr(txd_off + 0x30, txd_ents);
        sys.put_u64(txd_off + 0x38, txd_cnt);
        txd_off
    };

    // Build 4 shaders: 0=body, 1=costume, 2=face, 3=hair
    let pt_opaque_off = sys.push_bytes(op_pt, 16);

    let direct_slots = !no_txd && std::env::var_os("ZDD_DIRECT_SLOTS").is_some();
    let texref_for = |sys: &mut SysBuf, name: &str, direct: bool| -> usize {
        let h32 = joaat(name);
        if !no_txd {
            if direct {
                return txd_items.iter().find(|(hash, _)| *hash == h32)
                    .expect("shader texture missing from embedded dictionary").1;
            }
            let rec = emit_texture_key(sys, name64(name), h32);
            return emit_texture_slot(sys, rec);
        }
        // 诊断开关：
        //   ZDD_TEX_H64=<hex>  把 h64 指到指定存储键（用来验证「贴图必须来自 ttdb」）
        //   ZDD_TEX_WHITE=1    指到内置 1x1 白贴图
        //   ZDD_TEX_MAP=<json> 逻辑名 -> 存储哈希（--ttpf-put 生成的 .map.json）
        //   默认              name64(贴图名)
        let h64 = if let Some(v) = std::env::var_os("ZDD_TEX_H64") {
            let s = v.to_string_lossy();
            u64::from_str_radix(s.trim().trim_start_matches("0x"), 16).unwrap_or(0)
        } else if std::env::var_os("ZDD_TEX_WHITE").is_some() {
            0x5d7a_3a87_cc19_967d
        } else if let Some(h) = tex_hash_override(name) {
            h
        } else {
            name64(name)
        };
        emit_ext_texref(sys, h64, h32)
    };

    let make_opaque_shader = |sys: &mut SysBuf, diff_name: &str, norm_name: &str| -> usize {
        let direct = direct_slots && diff_name != t_white.name;
        let r_diff = texref_for(sys, diff_name, direct);
        let r_spec = texref_for(sys, &t_flat_spec.name, direct);
        let r_white = texref_for(sys, &t_white.name, direct);
        let r_norm = texref_for(sys, norm_name, direct);
        let r_spec2 = texref_for(sys, &t_flat_spec.name, direct);

        let cb_off = sys.push_bytes(op_cb, 16);
        sys.put_ptr(cb_off, cb_off + 8); // fix internal constant buffer pointer!

        // grmShader::Place -> 0x1455ad1d0 resets sh->ta to cb_off + op_cb.len() (8-byte aligned!).
        // Keep ta_off strictly contiguous immediately after cb_off with 8-byte alignment.
        let ta_off = sys.alloc(7 * 8, 8);
        assert_eq!(ta_off, cb_off + op_cb.len());
        // ZDD_NO_TEXREFS=1: 所有贴图槽留空。用于把「texref 结构」和「骨骼表」两个变量分开。
        if std::env::var_os("ZDD_NO_TEXREFS").is_none() {
            sys.put_ptr(ta_off + 0 * 8, r_diff);
            sys.put_ptr(ta_off + 3 * 8, r_spec);
            sys.put_ptr(ta_off + 4 * 8, r_white);
            sys.put_ptr(ta_off + 5 * 8, r_norm);
            sys.put_ptr(ta_off + 6 * 8, r_spec2);
        }

        let sh = sys.alloc(0x40, 16);
        sys.put_u32(sh + 0x00, 0x7574_b09b);
        sys.0[sh + 0x04..sh + 0x08].copy_from_slice(b"atem");
        sys.put_ptr(sh + 0x08, cb_off);
        sys.put_ptr(sh + 0x10, ta_off);
        sys.put_ptr(sh + 0x20, pt_opaque_off);
        sys.put_u64(sh + 0x38, 0x0000_ff01_0140_0000);
        sh
    };

    let shaders = [
        // sh[0] is overwritten at runtime by CPed headskin (0x1435a1bd0) on head components;
        // reserve sh[0] as an unused dummy so real Shinano shaders sh[1..=4] keep their textures.
        make_opaque_shader(&mut sys, &t_white.name, &t_flat_n.name),
        make_opaque_shader(&mut sys, &t_body.name, &t_flat_n.name),
        make_opaque_shader(&mut sys, &t_costume.name, &t_costume_n.name),
        make_opaque_shader(&mut sys, &t_face.name, &t_flat_n.name),
        make_opaque_shader(&mut sys, &t_hair.name, &t_hair_n.name),
    ];

    let sh_arr = sys.alloc(shaders.len() * 8, 16);
    for (i, &sh) in shaders.iter().enumerate() {
        sys.put_ptr(sh_arr + 8 * i, sh);
    }
    let sg_off = sys.alloc(0x40, 16);
    // ZDD_NO_TXD=1: 不挂内嵌 pgDictionary（sg->txd = NULL）。
    if no_txd {
        sys.put_u64(sg_off + 0x08, 0);
    } else {
        sys.put_ptr(sg_off + 0x08, txd_off);
    }
    sys.put_ptr(sg_off + 0x10, sh_arr);
    sys.put_u16(sg_off + 0x18, shaders.len() as u16);
    sys.put_u16(sg_off + 0x1a, shaders.len() as u16);

    // Build Geometries
    let mut geom_ptrs = Vec::with_capacity(parts.len());
    let mut shader_indices = Vec::with_capacity(parts.len());
    let (mut gmin, mut gmax) = ([f32::MAX; 3], [f32::MIN; 3]);
    let mut part_boxes = Vec::with_capacity(parts.len());

    for part in &parts {
        let built = build_geometry(part, &bone_to_local)?;

        let vb_aux = sys.alloc(32, 16);
        sys.put_u64(vb_aux + 16, 0xffff_ffff_ffff_0214);
        let ib_aux = sys.alloc(32, 16);
        sys.put_u64(ib_aux + 16, 0xffff_ffff_ffff_0214);

        // Align GFX buffers to 16 bytes
        let vb_gfx_off = gfx.len();
        gfx.extend_from_slice(&built.mesh_blob);
        let ib_gfx_off = gfx.len();
        gfx.extend_from_slice(&built.index_blob);

        // grcVertexFormat (0x140 bytes)
        let fmt_off = sys.alloc(0x140, 16);
        for (slot, &(off, sz, enc)) in built.stream_offsets.iter().enumerate() {
            sys.put_u32(fmt_off + slot * 4, off as u32);
            sys.0[fmt_off + 0xd0 + slot] = sz;
            sys.0[fmt_off + 0x104 + slot] = enc;
        }
        let fmt_stride: u32 = built.stream_offsets.iter().map(|&(_, sz, _)| sz as u32).sum();
        sys.put_u32(fmt_off + 0x138, ((built.vcount as u32) << 10) | (fmt_stride << 2) | 1);

        let vb_off = sys.alloc(0x60, 16);
        let vb_dw = (built.mesh_blob.len() / 4) as u64;
        sys.put_u64(vb_off + 0x08, (0x0009_0004u64 << 32) | vb_dw);
        sys.put_u64(vb_off + 0x10, 0x1601);
        sys.put_gfx(vb_off + 0x18, vb_gfx_off);
        sys.put_ptr(vb_off + 0x28, vb_aux);
        sys.put_ptr(vb_off + 0x40, fmt_off);

        let ib_off = sys.alloc(0x40, 16);
        let ib_dw = (built.index_blob.len() / 4) as u64;
        sys.put_u64(ib_off + 0x08, (0x0008_0004u64 << 32) | ib_dw);
        sys.put_u64(ib_off + 0x10, 0x1380);
        sys.put_gfx(ib_off + 0x18, ib_gfx_off);
        sys.put_ptr(ib_off + 0x28, ib_aux);

        let nml = (u32::from_le_bytes(built.index_blob[0..4].try_into().unwrap()) & 0xffff) as u64;
        let ntri = u32::from_le_bytes(built.index_blob[4..8].try_into().unwrap()) as u64;
        let nref = u32::from_le_bytes(built.index_blob[8..12].try_into().unwrap()) as u64;

        let ib_holder = sys.alloc(0x20, 16);
        sys.put_ptr(ib_holder, ib_off);
        sys.put_u64(ib_holder + 0x08, nml | (ntri << 16) | (nref << 40));

        let g_off = sys.alloc(0x58, 16);
        sys.put_ptr(g_off + 0x08, vb_off);
        sys.put_u32(g_off + 0x2c, bone_palette.len() as u32);
        sys.put_ptr(g_off + 0x40, ib_holder);

        let (mut pmin, mut pmax) = ([f32::MAX; 3], [f32::MIN; 3]);
        for p in &part.positions {
            for k in 0..3 {
                pmin[k] = pmin[k].min(p[k]);
                pmax[k] = pmax[k].max(p[k]);
                gmin[k] = gmin[k].min(p[k]);
                gmax[k] = gmax[k].max(p[k]);
            }
        }
        part_boxes.push((pmin, pmax));
        geom_ptrs.push(g_off);
        shader_indices.push(part.shader_idx + 1);
    }

    // AABBs: model total, then per geometry (vec4 min, vec4 max)
    let aabb_off = sys.alloc((1 + parts.len()) * 32, 16);
    let write_box = |sys: &mut SysBuf, at: usize, mn: [f32; 3], mx: [f32; 3]| {
        for k in 0..3 {
            sys.put_f32(at + 4 * k, mn[k]);
            sys.put_f32(at + 16 + 4 * k, mx[k]);
        }
    };
    write_box(&mut sys, aabb_off, gmin, gmax);
    for (i, &(mn, mx)) in part_boxes.iter().enumerate() {
        write_box(&mut sys, aabb_off + (i + 1) * 32, mn, mx);
    }

    let g_arr = sys.alloc(geom_ptrs.len() * 8, 16);
    for (i, &g) in geom_ptrs.iter().enumerate() {
        sys.put_ptr(g_arr + 8 * i, g);
    }
    let sh_idx_arr = sys.alloc(shader_indices.len() * 2, 16);
    for (i, &s) in shader_indices.iter().enumerate() {
        sys.put_u16(sh_idx_arr + 2 * i, s);
    }
    let pal_off = sys.alloc(bone_palette.len() * 4, 16);
    for (i, &bh) in bone_palette.iter().enumerate() {
        sys.put_u32(pal_off + 4 * i, bh);
    }

    let ng = parts.len() as u64;
    let m_off = sys.alloc(0x40, 16);
    sys.put_ptr(m_off + 0x08, g_arr);
    sys.put_u16(m_off + 0x10, ng as u16);
    sys.put_u16(m_off + 0x12, ng as u16);
    sys.put_u16(m_off + 0x14, bone_palette.len() as u16);
    sys.put_u16(m_off + 0x16, ng as u16);
    sys.put_ptr(m_off + 0x18, aabb_off);
    sys.put_ptr(m_off + 0x20, sh_idx_arr);
    sys.put_ptr(m_off + 0x28, pal_off);
    sys.put_u64(
        m_off + 0x30,
        (ng << 48) | (((ng << 1) | 1) << 40) | (0xffu64 << 32) | 0x0500 | (bone_palette.len() as u64),
    );

    let m_arr = sys.alloc(8, 16);
    sys.put_ptr(m_arr, m_off);
    let lod0 = sys.alloc(0x20, 16);
    sys.put_ptr(lod0, m_arr);
    sys.put_u16(lod0 + 8, 1);
    sys.put_u16(lod0 + 10, 1);

    let dr_name = format!("{member_stem}.#dr\0");
    let dr_name_off = sys.push_bytes(dr_name.as_bytes(), 16);

    let dr_off = sys.alloc(0xe0, 16);
    sys.put_ptr(dr_off + 0x10, sg_off);
    // Bounding sphere (center + radius, with +1.0 Z ped offset for Drawable bounds)
    let cx = (gmin[0] + gmax[0]) * 0.5;
    let cy = (gmin[1] + gmax[1]) * 0.5;
    let cz = (gmin[2] + gmax[2]) * 0.5 + 1.0;
    let rad = (((gmax[0] - gmin[0]).powi(2) + (gmax[1] - gmin[1]).powi(2) + (gmax[2] - gmin[2]).powi(2)).sqrt() * 0.5) + 0.1;
    sys.put_f32(dr_off + 0x20, cx);
    sys.put_f32(dr_off + 0x24, cy);
    sys.put_f32(dr_off + 0x28, cz);
    sys.put_f32(dr_off + 0x2c, rad);
    for k in 0..3 {
        let pad_z = if k == 2 { 1.0 } else { 0.0 };
        sys.put_f32(dr_off + 0x30 + 4 * k, gmin[k] + pad_z);
        sys.put_f32(dr_off + 0x40 + 4 * k, gmax[k] + pad_z);
    }
    sys.put_ptr(dr_off + 0x50, lod0);
    sys.put_f32(dr_off + 0x70, 50.0);
    sys.put_f32(dr_off + 0x74, 100.0);
    sys.put_f32(dr_off + 0x78, 200.0);
    sys.put_f32(dr_off + 0x7c, 9998.0);
    sys.put_u32(dr_off + 0x80, 0x0000_ff01);
    sys.put_ptr(dr_off + 0xa8, dr_name_off);

    let blockmap = sys.alloc(32, 16);
    sys.put_u64(blockmap + 8, 0x101);
    let codes_off = sys.alloc(16, 16);
    sys.put_u32(codes_off, joaat(member_stem));
    let ents_off = sys.alloc(16, 16);
    sys.put_ptr(ents_off, dr_off);

    // Populate pgDictionary root at 0x00..0x40
    sys.put_ptr(0x08, blockmap);
    sys.put_u64(0x18, 1);
    sys.put_ptr(0x20, codes_off);
    sys.put_u64(0x28, 0x0001_0001);
    sys.put_ptr(0x30, ents_off);
    sys.put_u64(0x38, 0x0001_0001);

    // Align sys & gfx to 16 bytes
    let virt = sys.align(16);
    while gfx.len() % 16 != 0 {
        gfx.push(0);
    }

    let mut out = Vec::with_capacity(virt + gfx.len());
    out.extend_from_slice(&sys.0);
    out.extend_from_slice(&gfx);

    if let Some(p) = out_zdd.parent() {
        std::fs::create_dir_all(p)?;
    }
    std::fs::write(out_zdd, &out)?;
    let mut s = out_zdd.as_os_str().to_os_string();
    s.push(".virt");
    std::fs::write(PathBuf::from(s), virt.to_string())?;
    println!("Wrote {} (total={} B, virt={virt}, phys={})", out_zdd.display(), out.len(), gfx.len());
    Ok(())
}

/// Hide every model of a drawable instead of "collapsing" it.
///
/// The old collapse zeroed the mesh blob's position base (+0x60) and step
/// (+0x70). That does not remove geometry: all vertices land on (0,0,0) in
/// model space and skinning still transforms them, so every triangle becomes
/// a blade stretched between bone positions — the spikes in game.
///
/// Hiding sets the model record's geometry count and capacity (+0x10, +0x12)
/// to 0, so the renderer never walks the geometries at all.
/// 把我们的网格「嫁接」进一个原版 drawable。
///
/// 为什么这么做：自造的 shader group + texref 让引擎绑不上贴图
/// （`texref+0x00 = 0` 会被跳过，非 0 又会在 `pgDictionary::Place` 崩），
/// 而原版 drawable 的贴图绑定是**已经验证能工作**的（13:35 那次夹克上的噪点就是证据）。
///
/// 做法：直接以原版 sys 页为前缀（所有原版指针因此仍然有效），
/// 只把 LOD0 的模型数组换成我们的几何体，再把 diffuse 那个 texref 的 hash64 换成我们的存储键。
fn graft_zdd(glb: &Path, out: &Path, vanilla_zdd: &Path, vanilla_virt: usize, diffuse_hash: Option<u64>) -> Result<()> {
    let vraw = std::fs::read(vanilla_zdd).with_context(|| format!("读 {}", vanilla_zdd.display()))?;
    ensure!(vanilla_virt <= vraw.len(), "virt 大于文件");
    let (v_sys, v_gfx) = vraw.split_at(vanilla_virt);
    let (parts, bone_palette) = load_parts_from_glb(glb)?;
    let bone_to_local: HashMap<u32, u16> = bone_palette.iter().enumerate().map(|(i, &h)| (h, i as u16)).collect();
    println!(
        "嫁接：原版 {} 字节（sys {} / gfx {}），我们的 {} 个部件 / {} 骨骼",
        vraw.len(), v_sys.len(), v_gfx.len(), parts.len(), bone_palette.len()
    );

    let mut sys = SysBuf(v_sys.to_vec());
    let mut gfx = v_gfx.to_vec();
    while gfx.len() % 16 != 0 {
        gfx.push(0);
    }

    // 原版 drawable 记录（根 pgDictionary +0x30 -> 条目 -> drawable）
    let rd = |s: &SysBuf, o: usize| u64::from_le_bytes(s.0[o..o + 8].try_into().unwrap());
    let ents = (rd(&sys, 0x30) & 0x0FFF_FFFF) as usize;
    let drw = (rd(&sys, ents) & 0x0FFF_FFFF) as usize;
    ensure!(drw + 0xe0 <= sys.0.len(), "原版 drawable 记录越界");
    println!("  原版 drawable @{drw:#x}");

    // 几何体：全部用 0 号 shader（原版 shader group 只有 1 个）
    let mut geom_ptrs = Vec::with_capacity(parts.len());
    let (mut gmin, mut gmax) = ([f32::MAX; 3], [f32::MIN; 3]);
    let mut part_boxes = Vec::with_capacity(parts.len());

    for part in &parts {
        let built = build_geometry(part, &bone_to_local)?;

        let vb_aux = sys.alloc(32, 16);
        sys.put_u64(vb_aux + 16, 0xffff_ffff_ffff_0214);
        let ib_aux = sys.alloc(32, 16);
        sys.put_u64(ib_aux + 16, 0xffff_ffff_ffff_0214);

        let vb_gfx_off = gfx.len();
        gfx.extend_from_slice(&built.mesh_blob);
        let ib_gfx_off = gfx.len();
        gfx.extend_from_slice(&built.index_blob);

        let fmt_off = sys.alloc(0x140, 16);
        for (slot, &(off, sz, enc)) in built.stream_offsets.iter().enumerate() {
            sys.put_u32(fmt_off + slot * 4, off as u32);
            sys.0[fmt_off + 0xd0 + slot] = sz;
            sys.0[fmt_off + 0x104 + slot] = enc;
        }
        let fmt_stride: u32 = built.stream_offsets.iter().map(|&(_, sz, _)| sz as u32).sum();
        sys.put_u32(fmt_off + 0x138, ((built.vcount as u32) << 10) | (fmt_stride << 2) | 1);

        let vb_off = sys.alloc(0x60, 16);
        sys.put_u64(vb_off + 0x08, (0x0009_0004u64 << 32) | (built.mesh_blob.len() / 4) as u64);
        sys.put_u64(vb_off + 0x10, 0x1601);
        sys.put_gfx(vb_off + 0x18, vb_gfx_off);
        sys.put_ptr(vb_off + 0x28, vb_aux);
        sys.put_ptr(vb_off + 0x40, fmt_off);

        let ib_off = sys.alloc(0x40, 16);
        sys.put_u64(ib_off + 0x08, (0x0008_0004u64 << 32) | (built.index_blob.len() / 4) as u64);
        sys.put_u64(ib_off + 0x10, 0x1380);
        sys.put_gfx(ib_off + 0x18, ib_gfx_off);
        sys.put_ptr(ib_off + 0x28, ib_aux);

        let nml = (u32::from_le_bytes(built.index_blob[0..4].try_into().unwrap()) & 0xffff) as u64;
        let ntri = u32::from_le_bytes(built.index_blob[4..8].try_into().unwrap()) as u64;
        let nref = u32::from_le_bytes(built.index_blob[8..12].try_into().unwrap()) as u64;
        let ib_holder = sys.alloc(0x20, 16);
        sys.put_ptr(ib_holder, ib_off);
        sys.put_u64(ib_holder + 0x08, nml | (ntri << 16) | (nref << 40));

        let g_off = sys.alloc(0x58, 16);
        sys.put_ptr(g_off + 0x08, vb_off);
        sys.put_u32(g_off + 0x2c, bone_palette.len() as u32);
        sys.put_ptr(g_off + 0x40, ib_holder);

        let (mut pmin, mut pmax) = ([f32::MAX; 3], [f32::MIN; 3]);
        for p in &part.positions {
            for k in 0..3 {
                pmin[k] = pmin[k].min(p[k]);
                pmax[k] = pmax[k].max(p[k]);
                gmin[k] = gmin[k].min(p[k]);
                gmax[k] = gmax[k].max(p[k]);
            }
        }
        part_boxes.push((pmin, pmax));
        geom_ptrs.push(g_off);
    }

    let aabb_off = sys.alloc((1 + parts.len()) * 32, 16);
    let write_box = |sys: &mut SysBuf, at: usize, mn: [f32; 3], mx: [f32; 3]| {
        for k in 0..3 {
            sys.put_f32(at + 4 * k, mn[k]);
            sys.put_f32(at + 16 + 4 * k, mx[k]);
        }
    };
    write_box(&mut sys, aabb_off, gmin, gmax);
    for (i, &(mn, mx)) in part_boxes.iter().enumerate() {
        write_box(&mut sys, aabb_off + (i + 1) * 32, mn, mx);
    }

    let g_arr = sys.alloc(geom_ptrs.len() * 8, 16);
    for (i, &g) in geom_ptrs.iter().enumerate() {
        sys.put_ptr(g_arr + 8 * i, g);
    }
    let sh_idx_arr = sys.alloc(geom_ptrs.len() * 2, 16); // 全 0：原版只有 1 个 shader
    // 原版 model 的调色板长度：shader 常量里的骨骼数按它来，数组短了会越界写（实测崩在
    // "write ... read-only"）。所以把我们的调色板补齐到原版的长度（重复最后一根）。
    let v_lod0 = (rd(&sys, drw + 0x50) & 0x0FFF_FFFF) as usize;
    let v_arr = (rd(&sys, v_lod0) & 0x0FFF_FFFF) as usize;
    let v_model = (rd(&sys, v_arr) & 0x0FFF_FFFF) as usize;
    let v_pal_n = (rd(&sys, v_model + 0x30) & 0xFF) as usize;
    let pal_len = bone_palette.len().max(v_pal_n);
    println!("  原版调色板 {v_pal_n} 根，我们 {} 根 -> 补齐到 {pal_len}", bone_palette.len());

    let pal_off = sys.alloc(pal_len * 4, 16);
    for i in 0..pal_len {
        let bh = bone_palette[i.min(bone_palette.len() - 1)];
        sys.put_u32(pal_off + 4 * i, bh);
    }

    let ng = parts.len() as u64;
    let m_off = sys.alloc(0x40, 16);
    sys.put_ptr(m_off + 0x08, g_arr);
    sys.put_u16(m_off + 0x10, ng as u16);
    sys.put_u16(m_off + 0x12, ng as u16);
    sys.put_u16(m_off + 0x14, pal_len as u16);
    sys.put_u16(m_off + 0x16, ng as u16);
    sys.put_ptr(m_off + 0x18, aabb_off);
    sys.put_ptr(m_off + 0x20, sh_idx_arr);
    sys.put_ptr(m_off + 0x28, pal_off);
    sys.put_u64(m_off + 0x30, (ng << 48) | (((ng << 1) | 1) << 40) | (0xffu64 << 32) | 0x0500 | (pal_len as u64));

    let m_arr = sys.alloc(8, 16);
    sys.put_ptr(m_arr, m_off);
    let lod0 = sys.alloc(0x20, 16);
    sys.put_ptr(lod0, m_arr);
    sys.put_u16(lod0 + 8, 1);
    sys.put_u16(lod0 + 10, 1);

    // 只换 LOD0，其余 LOD 槽清空，避免指回原版模型
    sys.put_ptr(drw + 0x50, lod0);
    for k in 1..4 {
        sys.put_u64(drw + 0x50 + 8 * k, 0);
    }
    // 清掉原版的布料附着表（+0x98 数量 / +0xa0 名字表）：我们的模型是刚性的，没有这些骨骼
    sys.put_u64(drw + 0x98, 0);
    sys.put_u64(drw + 0xa0, 0);

    // 用我们的包围盒（原版的是那件衣服的）
    let cx = (gmin[0] + gmax[0]) * 0.5;
    let cy = (gmin[1] + gmax[1]) * 0.5;
    let cz = (gmin[2] + gmax[2]) * 0.5 + 1.0;
    let rad = (((gmax[0] - gmin[0]).powi(2) + (gmax[1] - gmin[1]).powi(2) + (gmax[2] - gmin[2]).powi(2)).sqrt() * 0.5) + 0.1;
    sys.put_f32(drw + 0x20, cx);
    sys.put_f32(drw + 0x24, cy);
    sys.put_f32(drw + 0x28, cz);
    sys.put_f32(drw + 0x2c, rad);
    for k in 0..3 {
        let pad_z = if k == 2 { 1.0 } else { 0.0 };
        sys.put_f32(drw + 0x30 + 4 * k, gmin[k] + pad_z);
        sys.put_f32(drw + 0x40 + 4 * k, gmax[k] + pad_z);
    }

    // 把 diffuse 那条 texref 的 hash64 换成我们的存储键（hash32 保留原版的）
    if let Some(h) = diffuse_hash {
        let sg = (rd(&sys, drw + 0x10) & 0x0FFF_FFFF) as usize;
        let sh_arr = (rd(&sys, sg + 0x10) & 0x0FFF_FFFF) as usize;
        let sh = (rd(&sys, sh_arr) & 0x0FFF_FFFF) as usize;
        let ta = (rd(&sys, sh + 0x10) & 0x0FFF_FFFF) as usize;
        let slot = (rd(&sys, ta) & 0x0FFF_FFFF) as usize;
        let tref = (rd(&sys, slot + 0x30) & 0x0FFF_FFFF) as usize;
        ensure!(tref + 0x20 <= sys.0.len(), "texref 越界");
        let old = rd(&sys, tref + 8);
        sys.put_u64(tref + 0x08, h);
        println!("  diffuse texref @{tref:#x}: hash64 {old:016x} -> {h:016x}");
    }

    let virt = sys.align(16);
    while gfx.len() % 16 != 0 {
        gfx.push(0);
    }
    let mut data = sys.0;
    data.extend_from_slice(&gfx);
    if let Some(p) = out.parent() {
        std::fs::create_dir_all(p)?;
    }
    std::fs::write(out, &data)?;
    let mut s = out.as_os_str().to_os_string();
    s.push(".virt");
    std::fs::write(PathBuf::from(s), virt.to_string())?;
    println!("写出 {}（总 {} B，virt {}）", out.display(), data.len(), virt);
    Ok(())
}

fn hide_zdd(in_zdd: &Path, out_zdd: &Path, virt: usize) -> Result<()> {
    let mut data = std::fs::read(in_zdd).with_context(|| format!("reading {}", in_zdd.display()))?;
    ensure!(virt <= data.len(), "virt > file size");
    let (sys, gfx) = data.split_at_mut(virt);

    // Only touch files this pipeline already "collapsed": those carry a mesh blob
    // whose position base (+0x60) and step (+0x70) are all zero. Untouched
    // drawables (and the Shinano model itself) keep their geometry.
    let mut was_collapsed = false;
    let mut p = 0usize;
    while p + 0x20 <= sys.len() {
        let ptr = u64::from_le_bytes(sys[p + 0x18..p + 0x20].try_into().unwrap());
        let c = u16::from_le_bytes(sys[p + 0x0c..p + 0x0e].try_into().unwrap());
        let k = u16::from_le_bytes(sys[p + 0x0e..p + 0x10].try_into().unwrap());
        if (ptr >> 28) == 6 && c == 4 && k == 9 {
            let go = (ptr & 0x0fff_ffff) as usize;
            if go + 0x80 <= gfx.len() && gfx[go] == 0x42 && gfx[go + 1] == 0x40 {
                let zero = |a: usize| gfx[a..a + 12].iter().all(|&b| b == 0);
                if zero(go + 0x60) && zero(go + 0x70) {
                    was_collapsed = true;
                    break;
                }
            }
        }
        p += 8;
    }
    if !was_collapsed {
        return Ok(());
    }

    let ptr_at = |s: &[u8], at: usize| -> Option<usize> {
        if at + 8 > s.len() {
            return None;
        }
        let p = u64::from_le_bytes(s[at..at + 8].try_into().unwrap());
        (p >> 28 == 5).then_some((p & 0x0fff_ffff) as usize)
    };
    let u16_at = |s: &[u8], at: usize| -> Option<u16> {
        (at + 2 <= s.len()).then(|| u16::from_le_bytes(s[at..at + 2].try_into().unwrap()))
    };

    let mut hidden = 0usize;
    let dict_ents = ptr_at(sys, 0x30).context("no root dictionary entries")?;
    let dict_cnt = u16_at(sys, 0x28).unwrap_or(1) as usize;
    for i in 0..dict_cnt.max(1) {
        let Some(drw) = ptr_at(sys, dict_ents + 8 * i) else { continue };
        // 4 LOD slots at +0x50; each points at a {model array, count} entry.
        for lod in 0..4 {
            let Some(entry) = ptr_at(sys, drw + 0x50 + 8 * lod) else { continue };
            let Some(arr) = ptr_at(sys, entry) else { continue };
            let cnt = u16_at(sys, entry + 8).unwrap_or(0) as usize;
            for k in 0..cnt {
                let Some(model) = ptr_at(sys, arr + 8 * k) else { continue };
                if model + 0x14 <= sys.len() {
                    sys[model + 0x10..model + 0x14].fill(0);
                    hidden += 1;
                }
            }
        }
    }

    if let Some(par) = out_zdd.parent() {
        std::fs::create_dir_all(par)?;
    }
    std::fs::write(out_zdd, &data)?;
    let mut s = out_zdd.as_os_str().to_os_string();
    s.push(".virt");
    std::fs::write(PathBuf::from(s), virt.to_string())?;
    println!("Hidden {hidden} models in {} -> {}", in_zdd.display(), out_zdd.display());
    Ok(())
}

fn collapse_groom(in_g: &Path, out_g: &Path, virt: usize) -> Result<()> {
    let mut data = std::fs::read(in_g).with_context(|| format!("reading {}", in_g.display()))?;
    ensure!(virt <= data.len(), "virt > groom file size");
    let (sys, gfx) = data.split_at_mut(virt);
    ensure!(sys.len() >= 0x90 && sys[0x1a] == 3, "not a groom resource: {}", in_g.display());
    let tag = u32::from_le_bytes(sys[0x1c..0x20].try_into().unwrap());
    ensure!(tag == 0x7d8f_3db3, "bad groom tag {tag:#x} in {}", in_g.display());

    // Zero root_box/group_box? No, keep boxes & counts intact; collapse guide points B5 (xyz+w) & lengths B0 & width@0xF0
    if sys.len() >= 0xf2 {
        sys[0xf0..0xf2].fill(0);
    }
    if sys.len() >= 0x120 {
        sys[0x110..0x120].fill(0);
    }
    let desc_ptr = u64::from_le_bytes(sys[0x70..0x78].try_into().unwrap());
    let desc = (desc_ptr & 0x0fff_ffff) as usize;
    ensure!(desc + 0x20 <= sys.len(), "bad groom buffer desc");
    let gfx_ptr = u64::from_le_bytes(sys[desc + 0x18..desc + 0x20].try_into().unwrap());
    let base = (gfx_ptr & 0x0fff_ffff) as usize;
    ensure!(base + 0x60 <= gfx.len(), "bad groom gfx base");
    let g = &mut gfx[base..];
    let s = u16::from_le_bytes([g[0x58], g[0x59]]) as usize;
    let k = u32::from_le_bytes(g[0x5c..0x60].try_into().unwrap()) as usize;
    let b0 = u32::from_le_bytes(g[0x30..0x34].try_into().unwrap()) as usize;
    let b5 = u32::from_le_bytes(g[0x44..0x48].try_into().unwrap()) as usize;
    if b0 > 0 && b0 + s * 2 <= g.len() {
        g[b0..b0 + s * 2].fill(0);
    }
    if b5 + s * k * 8 <= g.len() {
        g[b5..b5 + s * k * 8].fill(0);
    }
    if let Some(par) = out_g.parent() {
        std::fs::create_dir_all(par)?;
    }
    std::fs::write(out_g, &data)?;
    let mut sv = out_g.as_os_str().to_os_string();
    sv.push(".virt");
    std::fs::write(PathBuf::from(sv), virt.to_string())?;
    Ok(())
}

fn collapse_dir(raw_dir: &Path, out_dir: &Path, is_groom: bool) -> Result<()> {
    let mut count = 0usize;
    let mut stack = vec![raw_dir.to_path_buf()];
    while let Some(dir) = stack.pop() {
        for ent in std::fs::read_dir(&dir)? {
            let ent = ent?;
            let p = ent.path();
            if p.is_dir() {
                stack.push(p);
                continue;
            }
            let name = p.file_name().and_then(|s| s.to_str()).unwrap_or("");
            if name.ends_with(".virt") {
                continue;
            }
            let virt_p = PathBuf::from(format!("{}.virt", p.display()));
            if !virt_p.exists() {
                continue;
            }
            let virt: usize = std::fs::read_to_string(&virt_p)?.trim().parse()?;
            let rel = p.strip_prefix(raw_dir)?;
            let out_p = out_dir.join(rel);
            if is_groom {
                collapse_groom(&p, &out_p, virt)?;
            } else if name.ends_with(".zdd") {
                hide_zdd(&p, &out_p, virt)?;
            } else {
                continue;
            }
            count += 1;
        }
    }
    println!("Batch hidden {count} files from {} -> {}", raw_dir.display(), out_dir.display());
    Ok(())
}

fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().collect();
    if args.get(1).map(String::as_str) == Some("--ttpf-put") {
        let store = PathBuf::from(args.get(2).context("need store .ttpf")?);
        let out = PathBuf::from(args.get(3).context("need output .ttpf")?);
        let plan = PathBuf::from(args.get(4).context("need plan.json")?);
        return ttpfs::put_from_plan(&store, &out, &plan);
    }
    if args.get(1).map(String::as_str) == Some("--graft") {
        // --graft <原版.zdd> <virt> <glb> <out.zdd> [diffuse_hash_hex]
        let van = PathBuf::from(args.get(2).context("need vanilla .zdd")?);
        let virt: usize = args.get(3).context("need virt")?.parse()?;
        let glb = PathBuf::from(args.get(4).context("need glb")?);
        let out = PathBuf::from(args.get(5).context("need out")?);
        let dh = match args.get(6) {
            Some(s) => Some(u64::from_str_radix(s.trim().trim_start_matches("0x"), 16)?),
            None => None,
        };
        return graft_zdd(&glb, &out, &van, virt, dh);
    }
    if args.get(1).map(String::as_str) == Some("--png-stats") {
        for p in args.iter().skip(2) {
            let img = tex::load_png_rgba(Path::new(p))?;
            let n = img.px.len() / 4;
            let mut hist = [0usize; 5];
            let mut amin = 255u8;
            for c in img.px.chunks_exact(4) {
                let a = c[3];
                amin = amin.min(a);
                hist[match a { 0 => 0, 255 => 4, 1..=63 => 1, 64..=191 => 2, _ => 3 }] += 1;
            }
            println!("{} {}x{}  像素 {}  alpha: 0={} 1-63={} 64-191={} 192-254={} 255={}  min={}",
                p, img.w, img.h, n, hist[0], hist[1], hist[2], hist[3], hist[4], amin);
        }
        return Ok(());
    }
    if args.get(1).map(String::as_str) == Some("--ttpf-info") {
        let store = ttpfs::Store::open(&PathBuf::from(args.get(2).context("need store .ttpf")?))?;
        println!("{} 个分块，{} 张贴图，虚拟空间 {:#x}", store.chunks.len(), store.descs.len(), store.virt_size);
        for h in args.iter().skip(3) {
            let v = u64::from_str_radix(h.trim_start_matches("0x"), 16)?;
            match store.find(v) {
                Some(i) => {
                    let d = store.descs[i];
                    println!("  {v:016x}: {}x{} mips {} DXGI {} tile {} virt {:#x}", d.width(), d.height(), d.mips_field(), d.dxgi(), d.tile(), d.virt());
                }
                None => println!("  {v:016x}: 没有"),
            }
        }
        return Ok(());
    }
    if args.get(1).map(String::as_str) == Some("--collapse") {
        let in_p = PathBuf::from(args.get(2).context("need input .zdd")?);
        let out_p = PathBuf::from(args.get(3).context("need output .zdd")?);
        let virt: usize = args.get(4).context("need virt size")?.parse()?;
        return hide_zdd(&in_p, &out_p, virt);
    }
    if args.get(1).map(String::as_str) == Some("--collapse-dir") {
        let in_d = PathBuf::from(args.get(2).context("need input dir")?);
        let out_d = PathBuf::from(args.get(3).context("need output dir")?);
        return collapse_dir(&in_d, &out_d, false);
    }
    if args.get(1).map(String::as_str) == Some("--collapse-grooms") {
        let in_d = PathBuf::from(args.get(2).context("need input dir")?);
        let out_d = PathBuf::from(args.get(3).context("need output dir")?);
        return collapse_dir(&in_d, &out_d, true);
    }
    let workspace = std::env::var_os("SHINANO_WORKSPACE").map(PathBuf::from)
        .unwrap_or(std::env::current_dir()?);
    let assets = std::env::var_os("SHINANO_ASSETS").map(PathBuf::from)
        .unwrap_or_else(|| workspace.join("assets/Shinano"));
    let glb = args.get(1).map(PathBuf::from).unwrap_or_else(|| workspace.join("exports/shinano/shinano_rigged.glb"));
    let stem = args.get(2).map(String::as_str).unwrap_or("player_story000_00_head_fr1_lat_000_m");
    let out = args.get(3).map(PathBuf::from).unwrap_or_else(|| workspace.join("work/shinano_out/1855f97dec865ca4.zdd"));
    let max_dim: u32 = args.get(4).and_then(|s| s.parse().ok()).unwrap_or(2048);

    build_zdd(
        &glb,
        stem,
        &out,
        &workspace.join("work/zdd_inspect/663d66951664c244.zdd"),
        &workspace.join("work/zdd_inspect/8edb7a29d80ded8d.zdd"),
        &assets.join("PNG"),
        max_tex_dim_clamp(max_dim),
    )
}

fn max_tex_dim_clamp(d: u32) -> u32 { d.clamp(256, 2048) }

/// `ZDD_TEX_MAP` 指向的 JSON：{"逻辑名": "16位十六进制存储哈希"}
fn tex_hash_override(name: &str) -> Option<u64> {
    use std::sync::OnceLock;
    static MAP: OnceLock<HashMap<String, u64>> = OnceLock::new();
    let m = MAP.get_or_init(|| {
        let Ok(p) = std::env::var("ZDD_TEX_MAP") else { return HashMap::new() };
        let Ok(s) = std::fs::read_to_string(&p) else {
            eprintln!("ZDD_TEX_MAP: 读不到 {p}");
            return HashMap::new();
        };
        let raw: HashMap<String, String> = match serde_json::from_str(&s) {
            Ok(v) => v,
            Err(e) => {
                eprintln!("ZDD_TEX_MAP: {p} 解析失败: {e}");
                return HashMap::new();
            }
        };
        raw.into_iter()
            .filter_map(|(k, v)| u64::from_str_radix(v.trim().trim_start_matches("0x"), 16).ok().map(|h| (k, h)))
            .collect()
    });
    m.get(name).copied()
}
