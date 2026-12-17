//! HUGIN/EODHD archive audit (QVM-R stage 1). Plan: `research/qvmr/PLAN.md`.
//!
//!     hugin_audit dir-cache                 scan the ZIP central directory once into out/cache/zip_dir.tsv.zst
//!     hugin_audit schema <member>...        schema, codec, row count and first rows of members
//!     hugin_audit parity                    S0: read 2 members per dataset, compare with the index row counts

mod archive;
mod etf_audit;
mod etf_backtest;
mod etf_infer;
mod grade;
mod listings;
mod macro20;
mod master;
mod splice;
mod membership;
mod pq;

use parquet::file::reader::{FileReader, SerializedFileReader};
use std::collections::{BTreeMap, HashSet};
use std::fs::File;
use std::io::Write;
use std::path::{Path, PathBuf};

pub const SEED: u64 = 20_261_216;

fn out_dir() -> PathBuf {
    let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("..").join("out");
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

fn cache() -> PathBuf {
    out_dir().join("cache").join("zip_dir.tsv.zst")
}

/// Deterministic xorshift64* for samples.
pub struct Rng(u64);
impl Rng {
    pub fn new(seed: u64) -> Self {
        Rng(seed.max(1))
    }
    pub fn below(&mut self, n: usize) -> usize {
        self.0 ^= self.0 >> 12;
        self.0 ^= self.0 << 25;
        self.0 ^= self.0 >> 27;
        (self.0.wrapping_mul(0x2545_F491_4F6C_DD1D) % n as u64) as usize
    }
}

/// Call `f` once per HUGIN index row with the named columns.
pub fn index_rows(cols: &[&str], f: impl FnMut(&[Option<&parquet::record::Field>])) {
    let reader = SerializedFileReader::new(File::open(archive::INDEX).expect("open index")).unwrap();
    pq::rows(&reader, cols, f);
}

fn print_parquet<R: parquet::file::reader::ChunkReader + 'static>(name: &str, reader: &SerializedFileReader<R>) {
    let meta = reader.metadata();
    println!("== {name}\nrows {}, row groups {}", meta.file_metadata().num_rows(), meta.num_row_groups());
    if meta.num_row_groups() > 0 {
        let codecs: Vec<String> = meta.row_group(0).columns().iter().map(|c| format!("{:?}", c.compression())).collect();
        println!("codecs {:?}", codecs.iter().collect::<HashSet<_>>());
    }
    parquet::schema::printer::print_schema(&mut std::io::stdout(), meta.file_metadata().schema());
    let n: usize = std::env::var("ROWS").map_or(3, |v| v.parse().unwrap());
    for row in reader.get_row_iter(None).unwrap().take(n) {
        println!("{}", row.unwrap());
    }
}

fn schema(members: &[String]) {
    let wanted: HashSet<String> = members.iter().cloned().collect();
    let found = archive::lookup(&cache(), &wanted);
    for m in members.iter().filter(|m| !found.contains_key(*m)) {
        println!("== {m}: not in the archive");
    }
    archive::for_each_member(&found, |name, data| {
        if !data.starts_with(b"PAR1") {
            let text = String::from_utf8_lossy(&data[..data.len().min(4000)]);
            println!("== {name} ({} bytes, not parquet)\n{text}", data.len());
            return;
        }
        print_parquet(name, &pq::open_bytes(data));
    });
}

fn parity() {
    const DATASETS: [&str; 10] =
        ["daily", "gap_daily", "fundamentals", "dividends", "splits", "gap_dividends", "gap_splits", "symbols", "reference_series", "rates"];
    let mut by_set: BTreeMap<String, Vec<(String, i64)>> = BTreeMap::new();
    index_rows(&["record_type", "dataset", "archive_member", "row_count"], |r| {
        let (Some("file"), Some(set), Some(member), Some(rows)) = (pq::s(r[0]), pq::s(r[1]), pq::s(r[2]), pq::i(r[3])) else { return };
        if DATASETS.contains(&set) && member.ends_with(".parquet") {
            by_set.entry(set.to_string()).or_default().push((member.to_string(), rows));
        }
    });
    let mut rng = Rng::new(SEED);
    let mut picked: BTreeMap<String, (String, i64)> = BTreeMap::new();
    for (set, mut members) in by_set {
        members.sort();
        for _ in 0..2.min(members.len()) {
            let (m, rows) = members.swap_remove(rng.below(members.len()));
            picked.insert(m, (set.clone(), rows));
        }
    }
    let found = archive::lookup(&cache(), &picked.keys().cloned().collect());
    let mut read: BTreeMap<String, i64> = BTreeMap::new();
    archive::for_each_member(&found, |name, data| {
        read.insert(name.to_string(), pq::open_bytes(data).metadata().file_metadata().num_rows());
    });
    let mut out = File::create(out_dir().join("s0_parity.csv")).unwrap();
    let mut list = File::create(out_dir().join("cache").join("s0_members.txt")).unwrap();
    writeln!(out, "member,dataset,index_rows,local_header,size,rows_read,ok").unwrap();
    let mut bad = 0;
    for (m, (set, rows)) in &picked {
        let (local, size) = found.get(m).copied().unwrap_or((0, 0));
        let got = read.get(m).copied();
        let ok = got == Some(*rows);
        bad += !ok as usize;
        writeln!(out, "{m},{set},{rows},{local},{size},{},{ok}", got.map_or(String::new(), |v| v.to_string())).unwrap();
        writeln!(list, "{m}").unwrap();
    }
    println!("parity: {} members, {} mismatches", picked.len(), bad);
}

#[cfg(test)]
mod tests {
    #[test]
    fn rng_is_spread() {
        let mut rng = super::Rng::new(super::SEED);
        let mut buckets = [0usize; 10];
        let first: Vec<usize> = (0..6).map(|_| rng.below(400_000)).collect();
        for _ in 0..100_000 {
            buckets[rng.below(10)] += 1;
        }
        println!("first draws {first:?}, buckets {buckets:?}");
        assert!(buckets.iter().all(|&b| (9_000..11_000).contains(&b)));
    }
}

/// S2: member counts and bytes per path pattern (symbol, year and file names masked) and extension.
fn layout() {
    use std::io::BufRead;
    let reader = std::io::BufReader::new(zstd::stream::read::Decoder::new(File::open(cache()).unwrap()).unwrap());
    let mut agg: BTreeMap<String, (u64, u64)> = BTreeMap::new();
    let symbolish = |c: &str| c.len() <= 24 && c.chars().all(|ch| ch.is_ascii_uppercase() || ch.is_ascii_digit() || "._-&^".contains(ch));
    for line in reader.lines() {
        let line = line.unwrap();
        let mut parts = line.split('\t');
        let name = parts.next().unwrap();
        let size: u64 = parts.nth(1).unwrap().parse().unwrap();
        let comps: Vec<&str> = name.split('/').collect();
        let last = comps.len() - 1;
        let masked: Vec<String> = comps
            .iter()
            .enumerate()
            .map(|(k, c)| match () {
                _ if k == last => format!("*{}", c.rfind('.').map_or("", |p| &c[p..])),
                _ if c.starts_with("symbol=") => "symbol=*".into(),
                _ if c.starts_with("year=") => "year=*".into(),
                _ if k >= 4 && symbolish(c) => "<sym>".into(),
                _ => c.to_string(),
            })
            .collect();
        let e = agg.entry(masked.join("/")).or_default();
        e.0 += 1;
        e.1 += size;
    }
    let mut out = File::create(out_dir().join("s2_layout.csv")).unwrap();
    writeln!(out, "pattern,members,bytes").unwrap();
    for (k, (n, b)) in &agg {
        writeln!(out, "{k},{n},{b}").unwrap();
    }
    println!("{} patterns", agg.len());
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let t = std::time::Instant::now();
    match args.first().map(String::as_str) {
        Some("dir-cache") => println!("{} directory entries cached", archive::build_cache(&cache())),
        Some("schema") => schema(&args[1..]),
        Some("file-schema") => {
            for p in &args[1..] {
                print_parquet(p, &SerializedFileReader::new(File::open(p).expect("open parquet")).unwrap());
            }
        }
        Some("parity") => parity(),
        Some("layout") => layout(),
        Some("master") => master::build(),
        Some("listings") => listings::run(),
        Some("members") => membership::run(),
        Some("bench") => splice::bench(),
        Some("splice") => {
            if let Some(flag) = args.get(1) {
                assert_eq!(flag, "--audit-subset", "unknown splice flag: {flag}");
            }
            splice::splice(args.get(1).is_some());
        }
        Some("grade") => grade::run(),
        Some("etf-audit") => etf_audit::run(),
        Some("macro20") => macro20::run(),
        Some("etf-backtest") => {
            for flag in &args[1..] {
                assert!(flag == "--include-outer" || flag == "--six-calendar", "unknown etf-backtest flag: {flag}");
            }
            etf_backtest::run(
                args[1..].iter().any(|f| f == "--include-outer"),
                args[1..].iter().any(|f| f == "--six-calendar"),
            );
        }
        Some("find") => {
            use std::io::BufRead;
            let reader = std::io::BufReader::new(zstd::stream::read::Decoder::new(File::open(cache()).unwrap()).unwrap());
            let limit: usize = args.get(2).map_or(5, |v| v.parse().unwrap());
            reader
                .lines()
                .map(Result::unwrap)
                .filter(|l| l.contains(args[1].as_str()))
                .take(limit)
                .for_each(|l| println!("{}", l.split('\t').next().unwrap()));
        }
        _ => {
            eprintln!("usage: hugin_audit dir-cache | schema <member>... | parity");
            std::process::exit(2);
        }
    }
    eprintln!("done in {:.1} s", t.elapsed().as_secs_f64());
}
