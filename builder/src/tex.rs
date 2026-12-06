use anyhow::{bail, Context, Result};
use block_compression::{encode::compress_rgba8, BC7Settings, CompressionVariant};
use std::path::Path;

pub struct RgbaImage {
    pub w: u32,
    pub h: u32,
    pub px: Vec<u8>, // RGBA8 row-major
}

pub fn load_png_rgba(path: &Path) -> Result<RgbaImage> {
    let f = std::fs::File::open(path).with_context(|| format!("opening {}", path.display()))?;
    let mut dec = png::Decoder::new(std::io::BufReader::new(f));
    dec.set_transformations(png::Transformations::EXPAND);
    let mut r = dec.read_info()?;
    let mut buf = vec![0u8; r.output_buffer_size().context("PNG too large")?];
    let info = r.next_frame(&mut buf)?;
    buf.truncate(info.buffer_size());
    let (w, h) = (info.width, info.height);
    let s: Vec<u8> = if info.bit_depth == png::BitDepth::Sixteen {
        buf.chunks_exact(2).map(|p| p[0]).collect()
    } else {
        buf
    };
    let px = match info.color_type {
        png::ColorType::Rgba => s,
        png::ColorType::Rgb => s.chunks_exact(3).flat_map(|p| [p[0], p[1], p[2], 255]).collect(),
        png::ColorType::GrayscaleAlpha => s.chunks_exact(2).flat_map(|p| [p[0], p[0], p[0], p[1]]).collect(),
        png::ColorType::Grayscale => s.iter().flat_map(|&g| [g, g, g, 255]).collect(),
        c => bail!("unsupported PNG color type {c:?} in {}", path.display()),
    };
    Ok(RgbaImage { w, h, px })
}

pub fn half(img: &RgbaImage) -> RgbaImage {
    let (w, h) = ((img.w / 2).max(1), (img.h / 2).max(1));
    let sample = |x: u32, y: u32, c: usize| -> u32 {
        let (x, y) = (x.min(img.w - 1) as usize, y.min(img.h - 1) as usize);
        img.px[(y * img.w as usize + x) * 4 + c] as u32
    };
    let mut px = Vec::with_capacity((w * h * 4) as usize);
    for y in 0..h {
        for x in 0..w {
            for c in 0..4 {
                let (sx, sy) = (2 * x, 2 * y);
                let v = (sample(sx, sy, c) + sample(sx + 1, sy, c) + sample(sx, sy + 1, c) + sample(sx + 1, sy + 1, c) + 2) / 4;
                px.push(v as u8);
            }
        }
    }
    RgbaImage { w, h, px }
}

pub fn downscale_to(mut img: RgbaImage, max_dim: u32) -> RgbaImage {
    while img.w > max_dim || img.h > max_dim {
        img = half(&img);
    }
    img
}

pub fn apply_alpha_mask(img: &mut RgbaImage, mask: &RgbaImage) {
    let mw = mask.w as usize;
    let mh = mask.h as usize;
    let w = img.w as usize;
    let h = img.h as usize;
    for y in 0..h {
        let my = (y * mh / h).min(mh - 1);
        for x in 0..w {
            let mx = (x * mw / w).min(mw - 1);
            let m = mask.px[(my * mw + mx) * 4];
            img.px[(y * w + x) * 4 + 3] = m;
        }
    }
}

/// Normal map in GTA VI uses BC5 (X, Y channels only; R->R, G->G).
/// Convert RGBA8 normal map into BC5/BC7/BC1 raw linear blocks.
fn compress_blocks(dxgi: u32, img: &RgbaImage) -> Result<Vec<u8>> {
    let variant = match dxgi {
        71 | 72 => CompressionVariant::BC1,
        83 => CompressionVariant::BC5,
        98 | 99 => CompressionVariant::BC7(BC7Settings::alpha_basic()),
        d => bail!("unsupported DXGI {d}"),
    };
    let (w, h) = (img.w as usize, img.h as usize);
    let (pw, ph) = (w.next_multiple_of(4), h.next_multiple_of(4));
    let mut padded = vec![0u8; pw * ph * 4];
    for y in 0..ph {
        for x in 0..pw {
            let o = (y.min(h - 1) * w + x.min(w - 1)) * 4;
            padded[(y * pw + x) * 4..][..4].copy_from_slice(&img.px[o..o + 4]);
        }
    }
    let mut out = vec![0u8; variant.blocks_byte_size(pw as u32, ph as u32)];
    compress_rgba8(variant, &padded, &mut out, pw as u32, ph as u32, pw as u32 * 4);
    Ok(out)
}

#[derive(Clone, Copy)]
enum Axis {
    X,
    Y,
}

/// ttpft 描述符 d1 bits 24-27 的平铺模式：0 = SW_64KB_D，1/2/3 = SW_4KB_S。
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Swizzle {
    /// SW_4KB_S（4 KiB 块）
    S4K,
    /// SW_64KB_D（64 KiB 块）
    D64K,
}

impl Swizzle {
    pub fn from_tile_mode(t: u32) -> Option<Swizzle> {
        match t {
            0 => Some(Swizzle::D64K),
            1..=3 => Some(Swizzle::S4K),
            _ => None,
        }
    }
}

fn equation(sw: Swizzle, bpe: u32) -> Result<&'static [(Axis, u8)]> {
    use Axis::*;
    Ok(match (sw, bpe) {
        (Swizzle::S4K, 16) => &[(Y, 0), (Y, 1), (X, 0), (X, 1), (Y, 2), (X, 2), (Y, 3), (X, 3)],
        (Swizzle::S4K, 8) => &[(X, 0), (Y, 0), (Y, 1), (X, 1), (X, 2), (Y, 2), (X, 3), (Y, 3), (X, 4)],
        (Swizzle::D64K, 16) => &[(X, 0), (Y, 0), (X, 1), (Y, 1), (Y, 2), (X, 2), (Y, 3), (X, 3), (Y, 4), (X, 4), (Y, 5), (X, 5)],
        (Swizzle::D64K, 8) => &[(X, 0), (Y, 0), (X, 1), (X, 2), (Y, 1), (Y, 2), (X, 3), (Y, 3), (X, 4), (Y, 4), (X, 5), (Y, 5), (X, 6)],
        _ => bail!("unsupported swizzle {sw:?} / bpe {bpe}"),
    })
}

pub struct EncodedTexture {
    pub name: String,
    pub width: u32,
    pub height: u32,
    pub mips: u32,
    pub dxgi: u32,
    pub bpe: u32,
    pub elems: u32,
    pub data: Vec<u8>,
}

/// 某平铺模式下 mip 链的总字节数（与 SixNG `gfx10::Layout::new` 逐位一致）。
/// `w_blocks` / `h_blocks` 是 mip 0 的**块**数（BC 格式 = 像素 / 4）。
pub fn layout_total(sw: Swizzle, w_blocks: u32, h_blocks: u32, mips: u32, bpe: u32) -> Option<u64> {
    let eq = equation(sw, bpe).ok()?;
    let nx = eq.iter().filter(|e| matches!(e.0, Axis::X)).count() as u32;
    let (bw, bh) = (1u32 << nx, 1u32 << (eq.len() as u32 - nx));
    let bs = (bw * bh * bpe) as u64;
    let log2 = 63 - bs.leading_zeros();
    let max_tail: u32 = if log2 <= 11 { 1 + (1 << (log2 - 9)) } else { log2 - 4 };
    let nm = mips.max(1);
    let dims: Vec<(u32, u32)> = (0..nm).map(|i| ((w_blocks >> i).max(1), (h_blocks >> i).max(1))).collect();
    let first = if nm == 1 {
        1
    } else {
        dims.iter().enumerate().position(|(i, &(mw, mh))| mw <= bw / 2 && mh <= bh && nm - i as u32 <= max_tail).unwrap_or(nm as usize)
    };
    let mut off = if first < nm as usize { bs } else { 0 };
    for i in (0..first).rev() {
        let (mw, mh) = dims[i];
        off += (mw.div_ceil(bw) * bw) as u64 * (mh.div_ceil(bh) * bh) as u64 * bpe as u64;
    }
    Some(off)
}

pub fn encode_s4k_texture(name: &str, img: RgbaImage, dxgi: u32) -> Result<EncodedTexture> {
    encode_texture(name, img, dxgi, Swizzle::S4K, 0)
}

/// 用 S4K 平铺、指定 mip 数编码（0 = 完整链）。
pub fn encode_s4k_texture_mips(name: &str, img: RgbaImage, dxgi: u32, mips: u32) -> Result<EncodedTexture> {
    encode_texture(name, img, dxgi, Swizzle::S4K, mips)
}

/// 按 donor 原有的平铺 / mip 数编码，用于「原地覆盖」。
pub fn encode_texture(name: &str, img: RgbaImage, dxgi: u32, sw: Swizzle, mips: u32) -> Result<EncodedTexture> {
    let (orig_w, orig_h) = (img.w, img.h);
    let bpe: u32 = match dxgi {
        71 | 72 => 8,
        83 | 98 | 99 => 16,
        d => bail!("unsupported dxgi {d}"),
    };
    let eq = equation(sw, bpe)?;
    let nx = eq.iter().filter(|e| matches!(e.0, Axis::X)).count() as u32;
    let (bw, bh) = (1u32 << nx, 1u32 << (eq.len() as u32 - nx));
    let tile_bytes = (bw * bh * bpe) as u64;
    // 与 gfx10::Layout 一致：块越大，能塞进 mip tail 的级数越多
    let log2 = 63 - tile_bytes.leading_zeros();
    let max_in_tail: u32 = if log2 <= 11 { 1 + (1 << (log2 - 9)) } else { log2 - 4 };

    let full_mips = 32 - img.w.max(img.h).leading_zeros();
    let mips = if mips == 0 { full_mips.clamp(1, 13) } else { mips.clamp(1, full_mips) };
    let mut img = img;
    let dims: Vec<(u32, u32)> = (0..mips).map(|i| (((img.w >> i).max(1)).div_ceil(4), ((img.h >> i).max(1)).div_ceil(4))).collect();

    let first_tail = if mips == 1 {
        1usize
    } else {
        dims.iter().enumerate().position(|(i, &(mw, mh))| mw <= bw / 2 && mh <= bh && mips - i as u32 <= max_in_tail).unwrap_or(mips as usize)
    };

    struct Place {
        ew: u32,
        eh: u32,
        off: u64,
        tail: Option<(u32, u32)>,
    }
    let mut places = Vec::with_capacity(mips as usize);
    for &(ew, eh) in &dims {
        places.push(Place { ew, eh, off: 0, tail: None });
    }
    let mut pos = if first_tail < mips as usize { tile_bytes } else { 0u64 };
    for i in (0..first_tail).rev() {
        let (ew, eh) = dims[i];
        places[i].off = pos;
        pos += (ew.div_ceil(bw) * bw) as u64 * (eh.div_ceil(bh) * bh) as u64 * bpe as u64;
    }
    let b256 = if bpe == 16 { (4u32, 4u32) } else { (8u32, 4u32) };
    for (k, p) in places.iter_mut().enumerate().skip(first_tail) {
        let m = max_in_tail - 1 - (k - first_tail) as u32;
        let mo: u32 = if m > 6 { 16 << m } else { m << 8 };
        let (mut mx, mut my) = (0u32, 0u32);
        for b in 0..6 {
            mx |= ((mo >> (9 + 2 * b)) & 1) << b;
            my |= ((mo >> (8 + 2 * b)) & 1) << b;
        }
        p.off = 0;
        p.tail = Some((mx * b256.0, my * b256.1));
    }

    let inblock = |x: u32, y: u32| -> u64 {
        let mut a = 0u64;
        for (k, &(axis, b)) in eq.iter().enumerate() {
            let v = match axis { Axis::X => x, Axis::Y => y };
            a |= (((v >> b) & 1) as u64) << k;
        }
        a
    };

    let mut out = vec![0u8; pos as usize];
    for (m, p) in places.iter().enumerate() {
        if m > 0 {
            img = half(&img);
        }
        let blocks = compress_blocks(dxgi, &img)?;
        let bpe_us = bpe as usize;
        for y in 0..p.eh {
            for x in 0..p.ew {
                let dst = match p.tail {
                    Some((cx, cy)) => (inblock(x + cx, y + cy) * bpe as u64) as usize,
                    None => {
                        let pitch = p.ew.div_ceil(bw) as u64;
                        let blk = (y / bh) as u64 * pitch + (x / bw) as u64;
                        (p.off + blk * tile_bytes + inblock(x % bw, y % bh) * bpe as u64) as usize
                    }
                };
                let src = (y as usize * p.ew as usize + x as usize) * bpe_us;
                out[dst..dst + bpe_us].copy_from_slice(&blocks[src..src + bpe_us]);
            }
        }
    }

    Ok(EncodedTexture {
        name: name.to_string(),
        width: orig_w,
        height: orig_h,
        mips,
        dxgi,
        bpe,
        elems: (pos / bpe as u64) as u32,
        data: out,
    })
}
