//! Read members of the HUGIN ZIP in place (read-only). Port of `strat-ae/research/strategy_ae/eodhd_stream.py`.
//!
//! Members are stored without compression, so one member is one byte range. The ZIP64 central directory (about
//! 4 million entries) is scanned once in chunks and written to a local cache (name, local header offset, size);
//! later runs look members up in the cache. Drive for desktop caches streamed bytes on C:, so every open of the
//! archive is preceded by the disk guard, with the archive closed.

use std::collections::{HashMap, HashSet};
use std::fs::File;
use std::io::{BufRead, BufReader, BufWriter, Read, Seek, SeekFrom, Write};
use std::path::Path;

pub const ARCHIVE: &str = r"G:\Mijn Drive\Einar\HUGIN_Stock_Data_Complete_2026-12-06.zip";
pub const INDEX: &str = r"G:\Mijn Drive\Einar\HUGIN index.parquet";
const CHUNK: u64 = 16 << 20;
const MIN_FREE: u64 = 6_000_000_000;
const RESUME_FREE: u64 = 8_000_000_000;
const BATCH: usize = 200;
const THREADS: usize = 4;

#[link(name = "kernel32")]
extern "system" {
    fn GetDiskFreeSpaceExW(dir: *const u16, avail: *mut u64, total: *mut u64, free: *mut u64) -> i32;
}

/// Bytes free for this user on C:.
pub fn free_c() -> u64 {
    let dir: Vec<u16> = "C:\\\0".encode_utf16().collect();
    let (mut avail, mut total, mut free) = (0u64, 0u64, 0u64);
    // SAFETY: `dir` is a NUL-terminated UTF-16 string and the three pointers are valid for writes.
    let ok = unsafe { GetDiskFreeSpaceExW(dir.as_ptr(), &mut avail, &mut total, &mut free) };
    assert!(ok != 0, "GetDiskFreeSpaceExW failed");
    avail
}

/// Below 6 GB free on C:, wait with the archive closed until 8 GB (the Drive cache is released), else stop.
pub fn disk_guard() {
    if free_c() >= MIN_FREE {
        return;
    }
    eprintln!("disk guard: C: below 6 GB, waiting");
    let start = std::time::Instant::now();
    while free_c() < RESUME_FREE {
        assert!(start.elapsed().as_secs() < 3600, "C: stays below the disk guard; stopped before the disk fills");
        std::thread::sleep(std::time::Duration::from_secs(10));
    }
}

fn u16le(b: &[u8], at: usize) -> u64 {
    u16::from_le_bytes([b[at], b[at + 1]]) as u64
}
fn u32le(b: &[u8], at: usize) -> u64 {
    u32::from_le_bytes(b[at..at + 4].try_into().unwrap()) as u64
}
fn u64le(b: &[u8], at: usize) -> u64 {
    u64::from_le_bytes(b[at..at + 8].try_into().unwrap())
}

/// Last start of `needle` that ends at or before `end`.
fn rfind(hay: &[u8], needle: &[u8], end: usize) -> Option<usize> {
    (0..=end.checked_sub(needle.len())?).rev().find(|&i| &hay[i..i + needle.len()] == needle)
}

/// (offset, size) of the ZIP64 central directory.
fn directory(path: &Path) -> (u64, u64) {
    let mut h = File::open(path).expect("open archive");
    let size = h.seek(SeekFrom::End(0)).unwrap();
    h.seek(SeekFrom::Start(size.saturating_sub(1 << 16))).unwrap();
    let mut tail = Vec::new();
    h.read_to_end(&mut tail).unwrap();
    let end = rfind(&tail, b"PK\x05\x06", tail.len()).expect("end of central directory not found");
    let locator = rfind(&tail, b"PK\x06\x07", end).expect("ZIP64 locator not found");
    h.seek(SeekFrom::Start(u64le(&tail, locator + 8))).unwrap();
    let mut head = [0u8; 56];
    h.read_exact(&mut head).unwrap();
    assert_eq!(&head[..4], b"PK\x06\x06", "ZIP64 end record signature mismatch");
    (u64le(&head, 48), u64le(&head, 40))
}

/// Scan the whole central directory once; write `name \t local_header \t size \t stored` (zstd TSV).
pub fn build_cache(cache: &Path) -> usize {
    let path = Path::new(ARCHIVE);
    let (start, size) = directory(path);
    std::fs::create_dir_all(cache.parent().unwrap()).unwrap();
    let mut out = zstd::stream::write::Encoder::new(BufWriter::new(File::create(cache).unwrap()), 3).unwrap();
    let (mut buf, mut at, mut done, mut count) = (Vec::<u8>::new(), 0usize, 0u64, 0usize);
    loop {
        if done < size && buf.len() - at < (1 << 20) {
            disk_guard();
            let n = CHUNK.min(size - done);
            let mut chunk = vec![0u8; n as usize];
            let mut h = File::open(path).unwrap();
            h.seek(SeekFrom::Start(start + done)).unwrap();
            h.read_exact(&mut chunk).unwrap();
            buf.drain(..at);
            buf.extend_from_slice(&chunk);
            at = 0;
            done += n;
            if done % (8 * CHUNK) == 0 || done == size {
                eprintln!("directory {}/{} MB, C: free {:.1} GB", done >> 20, size >> 20, free_c() as f64 / 1e9);
            }
        }
        if buf.len() - at < 46 {
            assert!(done == size && buf.len() == at, "truncated central directory");
            break;
        }
        assert_eq!(&buf[at..at + 4], b"PK\x01\x02", "central directory record signature mismatch");
        let method = u16le(&buf, at + 10);
        let (mut comp, mut raw) = (u32le(&buf, at + 20), u32le(&buf, at + 24));
        let (n, e, c) = (u16le(&buf, at + 28) as usize, u16le(&buf, at + 30) as usize, u16le(&buf, at + 32) as usize);
        let mut local = u32le(&buf, at + 42);
        assert!(buf.len() - at >= 46 + n + e + c, "truncated central directory record");
        let name = std::str::from_utf8(&buf[at + 46..at + 46 + n]).expect("member name is not UTF-8");
        let extra = &buf[at + 46 + n..at + 46 + n + e];
        let mut pos = 0;
        while pos + 4 <= extra.len() {
            let (tag, len) = (u16le(extra, pos), u16le(extra, pos + 2) as usize);
            if tag == 1 {
                // ZIP64 extra: uncompressed, compressed, local offset, each only when its 32-bit field is full.
                let mut v = (0..len / 8).map(|i| u64le(extra, pos + 4 + 8 * i));
                if raw == 0xFFFF_FFFF {
                    raw = v.next().unwrap();
                }
                if comp == 0xFFFF_FFFF {
                    comp = v.next().unwrap();
                }
                if local == 0xFFFF_FFFF {
                    local = v.next().unwrap();
                }
            }
            pos += 4 + len;
        }
        let stored = method == 0 && comp == raw;
        writeln!(out, "{name}\t{local}\t{comp}\t{}", stored as u8).unwrap();
        count += 1;
        at += 46 + n + e + c;
    }
    out.finish().unwrap().flush().unwrap();
    count
}

/// Local header offset and size of each wanted member; panics on a wanted member that is compressed.
pub fn lookup(cache: &Path, wanted: &HashSet<String>) -> HashMap<String, (u64, u64)> {
    let reader = BufReader::new(zstd::stream::read::Decoder::new(File::open(cache).expect("run dir-cache first")).unwrap());
    let mut found = HashMap::new();
    for line in reader.lines() {
        let line = line.unwrap();
        let mut parts = line.split('\t');
        let name = parts.next().unwrap();
        if wanted.contains(name) {
            let local: u64 = parts.next().unwrap().parse().unwrap();
            let size: u64 = parts.next().unwrap().parse().unwrap();
            assert_eq!(parts.next(), Some("1"), "member is compressed: {name}");
            found.insert(name.to_string(), (local, size));
        }
    }
    found
}

fn read_member(h: &mut File, local: u64, size: u64) -> std::io::Result<Vec<u8>> {
    h.seek(SeekFrom::Start(local))?;
    let mut head = [0u8; 30];
    h.read_exact(&mut head)?;
    if &head[..4] != b"PK\x03\x04" {
        return Err(std::io::Error::other("local header signature mismatch"));
    }
    let (n, e) = (u16le(&head, 26), u16le(&head, 28));
    h.seek(SeekFrom::Start(local + 30 + n + e))?;
    let mut data = vec![0u8; size as usize];
    h.read_exact(&mut data)?;
    Ok(data)
}

/// Read one batch with its own handle. Drive for desktop sometimes fails a read ("Incorrect function"):
/// retry up to 4 times with a fresh handle and a growing pause, then report the member as unreadable.
fn read_batch(batch: &[(&String, &(u64, u64))]) -> Vec<(String, std::io::Result<Vec<u8>>)> {
    let mut h = File::open(ARCHIVE).ok();
    batch
        .iter()
        .map(|(name, (local, size))| {
            let mut last = None;
            for attempt in 0..5u64 {
                if attempt > 0 {
                    std::thread::sleep(std::time::Duration::from_secs(5 * attempt));
                    h = File::open(ARCHIVE).ok();
                }
                match h.as_mut().map(|h| read_member(h, *local, *size)) {
                    Some(Ok(bytes)) => return ((*name).clone(), Ok(bytes)),
                    Some(Err(e)) => last = Some(e),
                    None => last = Some(std::io::Error::other("archive open failed")),
                }
            }
            ((*name).clone(), Err(last.unwrap()))
        })
        .collect()
}

/// Call `f(name, bytes)` for each member, in archive order. Reads run on THREADS handles at once (reads are
/// latency-bound: about 35 members/s on one handle); `f` runs on this thread. The disk guard runs between rounds.
/// Unreadable members are appended to `out/unreadable_members.csv` and counted, never dropped silently.
pub fn for_each_member(found: &HashMap<String, (u64, u64)>, mut f: impl FnMut(&str, Vec<u8>)) {
    let mut members: Vec<(&String, &(u64, u64))> = found.iter().collect();
    members.sort_by_key(|(_, (local, _))| *local);
    let (mut done, mut failed) = (0usize, Vec::new());
    for (i, round) in members.chunks(BATCH * THREADS).enumerate() {
        disk_guard();
        let results: Vec<Vec<(String, std::io::Result<Vec<u8>>)>> = std::thread::scope(|s| {
            let jobs: Vec<_> = round.chunks(BATCH).map(|batch| s.spawn(move || read_batch(batch))).collect();
            jobs.into_iter().map(|j| j.join().expect("reader thread")).collect()
        });
        for (name, result) in results.into_iter().flatten() {
            match result {
                Ok(bytes) => f(&name, bytes),
                Err(e) => failed.push(format!("{name},{}", e.to_string().replace(',', ";"))),
            }
        }
        done += round.len();
        if (i + 1) % 10 == 0 || done == members.len() {
            eprintln!("read {done}/{} members, {} unreadable, C: free {:.1} GB", members.len(), failed.len(), free_c() as f64 / 1e9);
        }
    }
    if !failed.is_empty() {
        let path = crate::out_dir().join("unreadable_members.csv");
        let new = !path.exists();
        let mut out = std::fs::OpenOptions::new().create(true).append(true).open(path).unwrap();
        if new {
            writeln!(out, "member,error").unwrap();
        }
        for line in &failed {
            writeln!(out, "{line}").unwrap();
        }
        eprintln!("WARNING: {} members unreadable after retries (listed in out/unreadable_members.csv)", failed.len());
    }
}
