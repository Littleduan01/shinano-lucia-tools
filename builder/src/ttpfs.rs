//! ttpft（RDS5）贴图库写入器 —— 原地覆盖模式。
//!
//! 只做一件事：把 donor 贴图**自己那段虚拟区间**的像素换成我们的数据。
//!
//! 刻意不动的东西（都是上一版「追加分块」动过、可能被引擎拒绝的）：
//!   * 分块数 n、虚拟空间大小 virt_size —— 不变
//!   * 所有描述符（尺寸 / DXGI / tile / mip 数 / loc）—— 不变
//!   * 分块的虚拟边界 —— 不变，只有被覆盖那几个分块的字节变了
//! 变的只有：被覆盖分块的压缩流长度，以及它们后面所有分块的 **file offset**。
//!
//! 所以编码必须精确匹配 donor 自己的 (宽, 高, DXGI, tile, mip 数)，
//! 字节数要等于 `tex::layout_total(...)`，否则直接报错。
//!
//! 虚拟地址编码（实测）：
//!   virt = 0x1000 + (b & 0xFFFFF) * 0x4000 + pages * 0x1000
//!   file = (a & 0x3FFFFFF) << 8
//!   fl   = (a >> 24) & 0xFC        // 低 4 位 = codec<<2，高 2 位 = pages
//!   codec 0x20 = zlib（peds_loose 里 12956 个分块有 11817 个是 zlib）
//!   pad  = b >> 20，分块数据之后在文件里的补零字节数

use anyhow::{bail, ensure, Context, Result};
use flate2::read::ZlibDecoder;
use flate2::write::ZlibEncoder;
use flate2::Compression;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};

use crate::tex::{self, Swizzle};

pub const HDR_LEN: usize = 0x18;
const PAGE: u64 = 0x1000;
const TILE: u64 = 0x4000;
const FL_ZLIB: u8 = 0x20;

#[derive(Clone, Copy, Debug)]
pub struct Chunk {
    pub file: u64,
    pub virt: u64,
    pub fl: u8,
    pub pad: u64,
}

#[derive(Clone, Copy, Debug)]
pub struct Desc {
    pub d0: u32,
    pub d1: u32,
    pub loc: u64,
    pub hash: u64,
}

impl Desc {
    pub fn width(&self) -> u32 {
        (self.d0 & 0x3FFF) + 1
    }
    pub fn height(&self) -> u32 {
        ((self.d0 >> 14) & 0x3FFF) + 1
    }
    pub fn mips_field(&self) -> u32 {
        (self.d0 >> 28) + 1
    }
    pub fn dxgi(&self) -> u32 {
        (self.d1 >> 3) & 0x7F
    }
    pub fn tile(&self) -> u32 {
        (self.d1 >> 24) & 0xF
    }
    pub fn virt(&self) -> u64 {
        (self.loc & 0x1F_FFFF) * PAGE + PAGE
    }
}

fn u32le(b: &[u8], o: usize) -> u32 {
    u32::from_le_bytes(b[o..o + 4].try_into().unwrap())
}
fn u64le(b: &[u8], o: usize) -> u64 {
    u64::from_le_bytes(b[o..o + 8].try_into().unwrap())
}

pub struct Store {
    pub path: PathBuf,
    pub buf: Vec<u8>,
    pub n: u32,
    pub virt_size: u64,
    /// 真实分块（不含终止符）
    pub chunks: Vec<Chunk>,
    /// 终止符
    pub term: Chunk,
    pub index_off: u64,
    pub first_chunk: u64,
    pub descs: Vec<Desc>,
    /// 每张贴图在虚拟空间里占的字节数（按 virt 排序后取到下一张的距离）
    pub spans: Vec<u64>,
}

impl Store {
    pub fn open(path: &Path) -> Result<Store> {
        let buf = std::fs::read(path).with_context(|| format!("读取 {}", path.display()))?;
        Self::parse(path.to_path_buf(), buf)
    }

    pub fn parse(path: PathBuf, buf: Vec<u8>) -> Result<Store> {
        ensure!(buf.len() > HDR_LEN, "文件太小");
        ensure!(&buf[..4] == b"RDS5", "不是 RDS5 库: {}", path.display());
        let n = u32le(&buf, 4);
        let virt_size = u32le(&buf, 8) as u64 | (buf[12] as u64) << 32;

        let mut all = Vec::with_capacity(n as usize);
        for i in 0..n as usize - 1 {
            let o = HDR_LEN + 8 * i;
            if o + 8 > buf.len() {
                break;
            }
            let (a, b) = (u32le(&buf, o), u32le(&buf, o + 4));
            if a == 0 && b == 0 {
                break;
            }
            let pages = (a >> 30) as u64;
            all.push(Chunk {
                file: ((a & 0x03FF_FFFF) as u64) << 8,
                virt: PAGE + (b & 0xF_FFFF) as u64 * TILE + pages * PAGE,
                fl: ((a >> 24) & 0xFC) as u8,
                pad: (b >> 20) as u64,
            });
        }
        let term = *all.last().context("分块表是空的")?;
        all.pop();
        let chunks = all;

        let index_off = ((0x10 + 8 * n as usize + 0xFF) & !0xFF) as u64;
        ensure!((index_off as usize + 16) < buf.len(), "索引越界");
        ensure!(&buf[index_off as usize..index_off as usize + 4] == b"ETPF", "索引处没有 ETPF");
        let nt = u32le(&buf, index_off as usize + 8) as usize;
        let mut descs = Vec::with_capacity(nt);
        for i in 0..nt {
            let o = index_off as usize + 0x10 + 16 * i;
            ensure!(o + 16 <= buf.len(), "描述符越界");
            let ho = index_off as usize + 0x10 + 16 * nt + 8 * i;
            ensure!(ho + 8 <= buf.len(), "哈希表越界");
            descs.push(Desc {
                d0: u32le(&buf, o),
                d1: u32le(&buf, o + 4),
                loc: u64le(&buf, o + 8),
                hash: u64le(&buf, ho),
            });
        }

        // 每张贴图占的字节数：按 virt 排序后，到下一张的距离
        let mut order: Vec<usize> = (0..descs.len()).collect();
        order.sort_by_key(|&i| descs[i].virt());
        let mut spans = vec![0u64; descs.len()];
        for w in order.windows(2) {
            spans[w[0]] = descs[w[1]].virt().saturating_sub(descs[w[0]].virt());
        }
        if let Some(&last) = order.last() {
            spans[last] = virt_size.saturating_sub(descs[last].virt());
        }

        let first_chunk = chunks.first().context("没有分块")?.file;
        Ok(Store { path, buf, n, virt_size, chunks, term, index_off, first_chunk, descs, spans })
    }

    pub fn find(&self, hash: u64) -> Option<usize> {
        self.descs.iter().position(|d| d.hash == hash)
    }

    /// donor 真正用的 mip 数：优先描述符字段，对不上就用 span 反推（复刻 sixng 的 fix_mip_counts）。
    pub fn resolve_mips(&self, i: usize, sw: Swizzle, bpe: u32) -> Result<u32> {
        let d = &self.descs[i];
        let (wb, hb) = (d.width().div_ceil(4), d.height().div_ceil(4));
        let span = self.spans[i];
        let field = d.mips_field();
        if tex::layout_total(sw, wb, hb, field, bpe) == Some(span) {
            return Ok(field);
        }
        let full = 32 - d.width().max(d.height()).leading_zeros();
        let fits: Vec<u32> = (1..=full).filter(|&m| tex::layout_total(sw, wb, hb, m, bpe) == Some(span)).collect();
        if fits.len() == 1 {
            return Ok(fits[0]);
        }
        Ok(field)
    }

    /// 解出 [virt, virt+len) 的虚拟字节（只处理 zlib / stored，够用来自检）。
    pub fn read_virtual(&self, virt: u64, len: u64) -> Result<Vec<u8>> {
        let mut out = vec![0u8; len as usize];
        let end = virt + len;
        for i in 0..self.chunks.len() {
            let (foff, v0) = (self.chunks[i].file, self.chunks[i].virt);
            let v1 = if i + 1 < self.chunks.len() { self.chunks[i + 1].virt } else { self.term.virt };
            if v1 <= virt || v0 >= end {
                continue;
            }
            let fnext = if i + 1 < self.chunks.len() { self.chunks[i + 1].file } else { self.term.file };
            let comp = &self.buf[foff as usize..(fnext - self.chunks[i].pad) as usize];
            let fl = self.chunks[i].fl;
            let raw = if fl & 0x1C == 0 {
                let mut r = Vec::new();
                ZlibDecoder::new(comp).read_to_end(&mut r).with_context(|| format!("分块 {i} 解压失败"))?;
                r
            } else {
                bail!("分块 {i} 是 BCPack（fl={fl:#x}），本工具不解");
            };
            let s = virt.max(v0);
            let e = end.min(v1).min(v0 + raw.len() as u64);
            if e > s {
                out[(s - virt) as usize..(e - virt) as usize].copy_from_slice(&raw[(s - v0) as usize..(e - v0) as usize]);
            }
        }
        Ok(out)
    }

    /// 原地覆盖后重建整个文件。
    pub fn rewrite(&self, out: &Path, edits: &[(u64, Vec<u8>)]) -> Result<()> {
        // 1) 算出每个分块的新原始数据（None = 原样保留）
        let mut new_raw: Vec<Option<Vec<u8>>> = vec![None; self.chunks.len()];
        for i in 0..self.chunks.len() {
            let v0 = self.chunks[i].virt;
            let v1 = if i + 1 < self.chunks.len() { self.chunks[i + 1].virt } else { self.term.virt };
            for (ev, data) in edits {
                let e1 = *ev + data.len() as u64;
                if v0 < e1 && v1 > *ev {
                    ensure!(v0 >= *ev && v1 <= e1, "分块 {i} 只被贴图范围部分覆盖（{v0:#x}..{v1:#x} vs {ev:#x}..{e1:#x}），拒绝原地覆盖");
                    let s = (v0 - ev) as usize;
                    let e = (v1 - ev) as usize;
                    new_raw[i] = Some(data[s..e].to_vec());
                }
            }
        }

        // 2) 顺序写出：头、表、索引原样，分块按需重压
        let mut out_buf: Vec<u8> = Vec::with_capacity(self.buf.len());
        // 头 + 分块表 + 索引起点之前的全部内容（索引区原样保留，稍后只回填表）
        out_buf.extend_from_slice(&self.buf[..self.first_chunk as usize]);
        let mut cur = self.first_chunk;
        let mut table = Vec::with_capacity(self.chunks.len() * 8 + 8);
        let mut touched = 0usize;

        for (i, c) in self.chunks.iter().enumerate() {
            let next_file = if i + 1 < self.chunks.len() { self.chunks[i + 1].file } else { self.term.file };
            match &new_raw[i] {
                None => {
                    let len = next_file - c.file;
                    table.extend_from_slice(&encode_entry(cur, c.virt, c.fl, c.pad)?);
                    out_buf.extend_from_slice(&self.buf[c.file as usize..(c.file + len) as usize]);
                    cur += len;
                }
                Some(raw) => {
                    let mut enc = ZlibEncoder::new(Vec::new(), Compression::new(6));
                    enc.write_all(raw)?;
                    let comp = enc.finish()?;
                    let padded = (comp.len() as u64).div_ceil(256) * 256;
                    let pad = padded - comp.len() as u64;
                    table.extend_from_slice(&encode_entry(cur, c.virt, FL_ZLIB, pad)?);
                    out_buf.extend_from_slice(&comp);
                    out_buf.resize(cur as usize + padded as usize, 0);
                    cur += padded;
                    touched += 1;
                }
            }
        }
        ensure!(cur == out_buf.len() as u64, "写出长度对不上");
        table.extend_from_slice(&encode_entry(cur, self.term.virt, self.term.fl, self.term.pad)?);

        // 3) 回填分块表
        let tstart = HDR_LEN;
        ensure!(tstart + table.len() <= self.index_off as usize, "新表越过了索引起点");
        out_buf[tstart..tstart + table.len()].copy_from_slice(&table);

        if let Some(p) = out.parent() {
            std::fs::create_dir_all(p)?;
        }
        std::fs::write(out, &out_buf).with_context(|| format!("写出 {}", out.display()))?;
        println!("写出 {}：{} 字节（原 {}），重压 {touched} 个分块", out.display(), out_buf.len(), self.buf.len());
        Ok(())
    }
}

fn encode_entry(file: u64, virt: u64, fl: u8, pad: u64) -> Result<[u8; 8]> {
    ensure!(file % 256 == 0, "file offset 未 256 对齐: {file:#x}");
    ensure!(file >> 8 <= 0x03FF_FFFF, "file offset 超出 26 位: {file:#x}");
    ensure!(virt >= PAGE, "virt 太小");
    let v = virt - PAGE;
    let pages = (v % TILE) / PAGE;
    ensure!(pages < 4, "pages 超出 2 位");
    let low = v / TILE;
    ensure!(low < 0x10_0000, "虚拟偏移超出 20 位: {low}");
    ensure!(pad < 0x1000, "pad 超出 12 位: {pad}");
    let a = (file >> 8) as u32 | ((fl as u32) << 24) | ((pages as u32) << 30);
    let b = low as u32 | ((pad as u32) << 20);
    let mut e = [0u8; 8];
    e[..4].copy_from_slice(&a.to_le_bytes());
    e[4..].copy_from_slice(&b.to_le_bytes());
    Ok(e)
}

// ---------------------------------------------------------------- 计划文件

#[derive(serde::Deserialize)]
struct Plan {
    #[serde(default)]
    png_dir: Option<String>,
    items: Vec<PlanItem>,
}

#[derive(serde::Deserialize)]
struct PlanItem {
    /// 逻辑名（ZDD 里的贴图名），写进 map 文件供 zdd 侧引用
    name: String,
    /// PNG 文件名（相对 png_dir）
    #[serde(default)]
    png: Option<String>,
    /// 纯色替代：[r,g,b,a]
    #[serde(default)]
    solid: Option<[u8; 4]>,
    /// 被覆盖的贴图哈希（16 位十六进制）
    donor: String,
}

pub fn put_from_plan(store_path: &Path, out: &Path, plan_path: &Path) -> Result<()> {
    let plan: Plan = serde_json::from_str(&std::fs::read_to_string(plan_path).with_context(|| format!("读 {}", plan_path.display()))?)?;
    let png_dir = plan.png_dir.map(PathBuf::from).unwrap_or_else(|| PathBuf::from("."));
    let store = Store::open(store_path)?;
    println!("库 {}：{} 个分块，{} 张贴图，虚拟空间 {:#x}", store.path.display(), store.chunks.len(), store.descs.len(), store.virt_size);

    let mut edits: Vec<(u64, Vec<u8>)> = Vec::new();
    let mut map = std::collections::BTreeMap::new();

    for it in &plan.items {
        let donor = u64::from_str_radix(it.donor.trim().trim_start_matches("0x"), 16).with_context(|| format!("donor 不是十六进制: {}", it.donor))?;
        let slot = store.find(donor).with_context(|| format!("库里没有贴图 {donor:016x}"))?;
        let d = store.descs[slot];
        let sw = Swizzle::from_tile_mode(d.tile()).with_context(|| format!("{}: 不认识的 tile mode {}", it.name, d.tile()))?;
        let bpe: u32 = match d.dxgi() {
            71 | 72 => 8,
            83 | 98 | 99 => 16,
            x => bail!("{}: 不支持的 DXGI {x}", it.name),
        };
        let mips = store.resolve_mips(slot, sw, bpe)?;
        let expect = tex::layout_total(sw, d.width().div_ceil(4), d.height().div_ceil(4), mips, bpe)
            .with_context(|| format!("{}: 算不出布局", it.name))?;
        println!(
            "  {} <- donor {:016x}：{}x{} DXGI {} tile {:?} mips {}，占 {} 字节",
            it.name, donor, d.width(), d.height(), d.dxgi(), sw, mips, expect
        );

        let img = if let Some(solid) = it.solid {
            let mut px = Vec::with_capacity((d.width() * d.height() * 4) as usize);
            for _ in 0..(d.width() * d.height()) {
                px.extend_from_slice(&solid);
            }
            tex::RgbaImage { w: d.width(), h: d.height(), px }
        } else {
            let p = png_dir.join(it.png.as_deref().with_context(|| format!("{} 既没 png 也没 solid", it.name))?);
            tex::load_png_rgba(&p)?
        };
        // 缩放到 donor 的尺寸（只缩不放）
        let img = shrink_to(img, d.width(), d.height());
        let enc = tex::encode_texture(&it.name, img, d.dxgi(), sw, mips)?;
        ensure!(enc.data.len() as u64 == expect, "{}: 编码 {} 字节 != donor 的 {}", it.name, enc.data.len(), expect);
        ensure!((enc.width, enc.height) == (d.width(), d.height()), "{}: 尺寸没对上", it.name);

        println!("    -> 编码 {} 字节，写 virt {:#x}", enc.data.len(), d.virt());
        edits.push((d.virt(), enc.data));
        map.insert(it.name.clone(), format!("{donor:016x}"));
    }

    store.rewrite(out, &edits)?;
    verify(out, &edits)?;

    let mut map_path = out.as_os_str().to_os_string();
    map_path.push(".map.json");
    std::fs::write(&map_path, serde_json::to_string_pretty(&map)?)?;
    println!("贴图哈希映射 -> {}", PathBuf::from(map_path).display());
    Ok(())
}

fn shrink_to(mut img: tex::RgbaImage, w: u32, h: u32) -> tex::RgbaImage {
    while img.w > w || img.h > h {
        img = tex::half(&img);
    }
    img
}

/// 自检：重开写出的文件，把每张贴图的虚拟区间解出来和编码结果逐字节比。
fn verify(path: &Path, edits: &[(u64, Vec<u8>)]) -> Result<()> {
    let s = Store::open(path)?;
    for (virt, data) in edits {
        let got = s.read_virtual(*virt, data.len() as u64)?;
        ensure!(got == *data, "自检失败：virt {virt:#x} 解出来的 {} 字节和编码结果不一致", data.len());
    }
    println!("自检通过：{} 张贴图的像素逐字节一致，{} 个分块，虚拟空间 {:#x}", edits.len(), s.chunks.len(), s.virt_size);
    Ok(())
}
