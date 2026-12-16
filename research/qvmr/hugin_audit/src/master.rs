//! S2 inventory and S3 listings: a security master from the index, the exchange symbol lists and the
//! fundamentals attributes. Nothing is inferred: a missing field stays empty.

use crate::{archive, out_dir, pq};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs::File;
use std::io::{BufRead, BufReader, BufWriter, Write};

/// A series whose last price is before this day ended before the archive end (daily data run to 2026-10-16).
pub const ENDED_BEFORE: &str = "2026-09-30";

#[derive(Default, Clone)]
pub struct Sec {
    pub first: String,
    pub last: String,
    pub rows: i64,
    pub gap_rows: i64,
    pub old_layout: bool,
    pub list_active: bool,
    pub list_delisted: bool,
    pub list_exchange: String,
    pub list_type: String,
    pub list_isin: String,
    pub list_name: String,
    pub attr: BTreeMap<&'static str, String>,
}

pub const ATTR: [&str; 13] = [
    "Type", "Exchange", "Name", "ISIN", "CUSIP", "CIK", "IsDelisted", "DelistedDate", "IPODate", "Sector", "GicSector",
    "CountryISO", "CurrencyCode",
];

pub fn exchange_of(symbol: &str) -> &str {
    symbol.rsplit_once('.').map_or("", |(_, e)| e)
}

fn symbol_of(member: &str) -> Option<String> {
    let comps: Vec<&str> = member.split('/').collect();
    comps.iter().find_map(|c| c.strip_prefix("symbol=")).map(str::to_string).or_else(|| {
        // older layout: .../<dataset>/v2/<SYM>/...
        let v2 = comps.iter().position(|c| *c == "v2")?;
        comps.get(v2 + 1).map(|s| s.to_string())
    })
}

fn lines_of_cache(prefix: &str, suffix: &str) -> Vec<String> {
    let cache = out_dir().join("cache").join("zip_dir.tsv.zst");
    let reader = BufReader::new(zstd::stream::read::Decoder::new(File::open(cache).unwrap()).unwrap());
    reader
        .lines()
        .map(Result::unwrap)
        .filter_map(|l| l.split('\t').next().map(str::to_string))
        .filter(|n| n.starts_with(prefix) && n.ends_with(suffix))
        .collect()
}

pub fn build() {
    let mut master: HashMap<String, Sec> = HashMap::new();
    // Spans and row counts sit on the per-symbol manifest records (the price-file records carry only the year).
    // Several manifests of one symbol are revisions, never summed: keep the one with the latest last date, then most rows.
    type Manifest = (String, i64, String, Vec<(String, i64)>); // last, rows, first, output files
    let mut best: HashMap<(String, String), Manifest> = HashMap::new();
    let mut revisions = 0u64;
    crate::index_rows(
        &["record_type", "dataset", "archive_member", "provider_symbol", "row_count", "first_date", "last_date", "output_files"],
        |r| {
            let (Some("file"), Some(set), Some(member)) = (pq::s(r[0]), pq::s(r[1]), pq::s(r[2])) else { return };
            if !(set == "daily" || set == "gap_daily") || !member.contains("/manifests/") {
                return;
            }
            let (Some(symbol), Some(rows)) = (pq::s(r[3]), pq::i(r[4])) else { return };
            let day = |k: usize| pq::s(r[k]).map(|v| v.get(..10).unwrap_or(v).to_string()).unwrap_or_default();
            let (first, last) = (day(5), day(6));
            let key = (set.to_string(), symbol.to_string());
            if let Some(b) = best.get(&key) {
                revisions += 1;
                if (&last, rows) <= (&b.0, b.1) {
                    return;
                }
            }
            best.insert(key, (last, rows, first, pq::files(r[7])));
        },
    );
    let mut inv: BTreeMap<(String, String, i64), (HashSet<String>, u64, i64)> = BTreeMap::new();
    let path = out_dir().join("cache").join("year_rows.tsv.zst");
    let mut year_rows = zstd::stream::write::Encoder::new(BufWriter::new(File::create(path).unwrap()), 3).unwrap();
    let mut mismatched = 0u64;
    for ((set, symbol), (last, rows, first, files)) in &best {
        let sec = master.entry(symbol.clone()).or_default();
        if set == "gap_daily" {
            sec.gap_rows = *rows;
        } else {
            (sec.rows, sec.first, sec.last) = (*rows, first.clone(), last.clone());
            sec.old_layout = files.iter().any(|(m, _)| !m.contains("/symbol="));
        }
        mismatched += (files.iter().map(|f| f.1).sum::<i64>() != *rows) as u64;
        for (m, n) in files {
            let year: i64 = m.split('/').find_map(|c| c.strip_prefix("year=")).and_then(|y| y.parse().ok()).unwrap_or(-1);
            let e = inv.entry((set.clone(), exchange_of(symbol).to_string(), year)).or_default();
            e.0.insert(symbol.clone());
            e.1 += 1;
            e.2 += n;
            if set == "daily" {
                writeln!(year_rows, "{symbol}\t{year}\t{n}").unwrap();
            }
        }
    }
    year_rows.finish().unwrap().flush().unwrap();
    let by_set = |s: &str| inv.iter().filter(|(k, _)| k.0 == s).map(|(_, v)| v.2).sum::<i64>();
    eprintln!(
        "index: {} manifests kept, {revisions} older revisions skipped, {mismatched} with file rows != manifest rows; rows daily {}, gap {}; {} symbols",
        best.len(), by_set("daily"), by_set("gap_daily"), master.len()
    );

    // Symbol lists: the manifest of a list shares its file hash and says whether the request was `delisted=1`.
    let manifests = lines_of_cache("data_private/eodhd/data04/manifests/symbols/", ".json");
    let lists = lines_of_cache("data_private/eodhd/data04/normalised/symbols/", ".parquet");
    let hash = |m: &str| m.rsplit('/').next().unwrap().split('.').next().unwrap().to_string();
    let mut delisted_hash: HashMap<String, bool> = HashMap::new();
    let wanted: HashSet<String> = manifests.iter().chain(lists.iter()).cloned().collect();
    let found = archive::lookup(&out_dir().join("cache").join("zip_dir.tsv.zst"), &wanted);
    let mut list_rows: Vec<(String, String, serde_json::Value)> = Vec::new(); // (list exchange, hash, record)
    archive::for_each_member(&found, |name, data| {
        if name.ends_with(".json") {
            let v: serde_json::Value = serde_json::from_slice(&data).expect("manifest json");
            delisted_hash.insert(hash(name), v.to_string().contains("\"delisted\":1"));
            return;
        }
        let exch = name.split('/').rev().nth(1).unwrap().to_string();
        let reader = pq::open_bytes(data);
        pq::rows(&reader, &["record_json"], |r| {
            if let Some(js) = pq::s(r[0]) {
                list_rows.push((exch.clone(), hash(name), serde_json::from_str(js).expect("record_json")));
            }
        });
    });
    let unknown_lists = lists.iter().filter(|l| !delisted_hash.contains_key(&hash(l))).count();
    assert_eq!(unknown_lists, 0, "symbol list without manifest");
    for (exch, h, rec) in &list_rows {
        let get = |k: &str| rec.get(k).and_then(|v| v.as_str()).unwrap_or("").to_string();
        let sec = master.entry(format!("{}.{exch}", get("Code"))).or_default();
        if delisted_hash[h] {
            sec.list_delisted = true;
        } else {
            sec.list_active = true;
        }
        for (slot, key) in [(&mut sec.list_exchange, "Exchange"), (&mut sec.list_type, "Type"), (&mut sec.list_isin, "Isin"), (&mut sec.list_name, "Name")] {
            let v = get(key);
            if slot.is_empty() && !v.is_empty() {
                *slot = v;
            }
        }
    }
    eprintln!("symbol lists: {} files, {} rows", lists.len(), list_rows.len());

    // Fundamentals attributes: General/* fields (snapshot at retrieval, not point in time).
    let attrs = lines_of_cache("data_private/eodhd/data04/normalised/fundamentals/v2/", ".parquet");
    let attrs: HashSet<String> = attrs.into_iter().filter(|m| m.contains("/attributes/")).collect();
    let found = archive::lookup(&out_dir().join("cache").join("zip_dir.tsv.zst"), &attrs);
    archive::for_each_member(&found, |name, data| {
        let symbol = symbol_of(name).expect("attributes without symbol");
        let reader = pq::open_bytes(data);
        let mut got: BTreeMap<&'static str, String> = BTreeMap::new();
        pq::rows(&reader, &["field_path", "value_text"], |r| {
            let (Some(path), Some(value)) = (pq::s(r[0]), pq::s(r[1])) else { return };
            if let Some(key) = path.strip_prefix("General/").and_then(|k| ATTR.iter().find(|a| **a == k)) {
                got.insert(key, value.trim().to_string());
            }
        });
        master.entry(symbol).or_default().attr = got;
    });
    eprintln!("attributes: {} files", found.len());

    write_inventory(&inv);
    write_master(&master);
}

fn write_inventory(inv: &BTreeMap<(String, String, i64), (HashSet<String>, u64, i64)>) {
    let mut out = BufWriter::new(File::create(out_dir().join("inventory_by_year.csv")).unwrap());
    writeln!(out, "dataset,exchange,year,symbols,files,rows").unwrap();
    for ((set, exch, year), (syms, files, rows)) in inv {
        writeln!(out, "{set},{exch},{year},{},{files},{rows}", syms.len()).unwrap();
    }
}

pub fn tsv_clean(v: &str) -> String {
    v.replace(['\t', '\n', '\r'], " ")
}

fn write_master(master: &HashMap<String, Sec>) {
    let mut out = BufWriter::new(File::create(out_dir().join("cache").join("master.tsv")).unwrap());
    let mut head = vec!["symbol", "exchange", "first", "last", "rows", "gap_rows", "old_layout", "list_active", "list_delisted",
        "list_exchange", "list_type", "list_isin", "list_name"];
    head.extend(ATTR.iter().map(|a| *a));
    writeln!(out, "{}", head.join("\t")).unwrap();
    let mut keys: Vec<&String> = master.keys().collect();
    keys.sort();
    for k in keys {
        let s = &master[k];
        let mut row = vec![k.clone(), exchange_of(k).to_string(), s.first.clone(), s.last.clone(), s.rows.to_string(),
            s.gap_rows.to_string(), (s.old_layout as u8).to_string(), (s.list_active as u8).to_string(),
            (s.list_delisted as u8).to_string(), s.list_exchange.clone(), s.list_type.clone(), s.list_isin.clone(), s.list_name.clone()];
        row.extend(ATTR.iter().map(|a| s.attr.get(a).cloned().unwrap_or_default()));
        writeln!(out, "{}", row.iter().map(|v| tsv_clean(v)).collect::<Vec<_>>().join("\t")).unwrap();
    }
}

/// Rows of `out/cache/master.tsv` as maps from column name to value.
pub fn load() -> Vec<HashMap<String, String>> {
    let reader = BufReader::new(File::open(out_dir().join("cache").join("master.tsv")).expect("run master first"));
    let mut lines = reader.lines().map(Result::unwrap);
    let head: Vec<String> = lines.next().unwrap().split('\t').map(str::to_string).collect();
    lines.map(|l| head.iter().cloned().zip(l.split('\t').map(str::to_string)).collect()).collect()
}
