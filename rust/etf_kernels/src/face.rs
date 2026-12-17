//! Balance-sheet face proof (fix 5: T-A01 claims, OD-9): which claim lines the face of a filing's balance
//! sheet presents. Input: presentation linkbases (`*_pre.xml`, or a `.xsd` with an embedded linkbase).
//! The first `presentationLink` whose role names a balance sheet (and is not a parenthetical, details, tables
//! or policies role) is the face; its concepts (`xlink:href` fragments, prefix and `...Abstract` headings
//! dropped) decide the flags. A face without a temporary-equity, preferred or non-controlling-interest line
//! states a zero for that claim (Reg S-X 5-02, ASC 480-10-S99-3A). The Python regex form is the test oracle.
use pyo3::prelude::*;
use rayon::prelude::*;

fn find(hay: &[u8], needle: &[u8], from: usize) -> Option<usize> {
    if from >= hay.len() {
        return None;
    }
    hay[from..].windows(needle.len()).position(|w| w == needle).map(|i| i + from)
}

fn contains_any(text: &str, needles: &[&str]) -> bool {
    needles.iter().any(|n| text.contains(n))
}

/// Value of the first attribute whose name is `name` or ends with `:name` inside one start tag.
fn attribute<'a>(tag: &'a [u8], name: &[u8]) -> Option<&'a [u8]> {
    let mut at = 0;
    while let Some(eq) = find(tag, b"=\"", at) {
        let start = tag[..eq].iter().rposition(|b| b.is_ascii_whitespace() || *b == b':').map_or(0, |i| i + 1);
        let end = find(tag, b"\"", eq + 2)?;
        if &tag[start..eq] == name {
            return Some(&tag[eq + 2..end]);
        }
        at = end + 1;
    }
    None
}

/// (role found, temporary-equity line, preferred line, non-controlling-interest line) of one linkbase.
pub fn face_of(doc: &[u8]) -> (bool, bool, bool, bool) {
    let mut at = 0;
    while let Some(lt) = find(doc, b"<", at) {
        let name_end = doc[lt + 1..]
            .iter()
            .position(|b| b.is_ascii_whitespace() || *b == b'>' || *b == b'/')
            .map_or(doc.len(), |i| i + lt + 1);
        let name = &doc[lt + 1..name_end];
        let local = name.rsplit(|b| *b == b':').next().unwrap_or(name);
        let Some(tag_end) = find(doc, b">", name_end) else { break };
        at = tag_end + 1;
        if local != b"presentationLink" {
            continue;
        }
        let role = attribute(&doc[lt..tag_end], b"role").map(|r| String::from_utf8_lossy(r).to_ascii_lowercase()).unwrap_or_default();
        let compact = role.replace('_', "");
        let body_end = {
            let mut close = Vec::from(&b"</"[..]);
            close.extend_from_slice(name);
            find(doc, &close, at).unwrap_or(doc.len())
        };
        if !contains_any(&compact, &["balancesheet", "financialposition", "statementofcondition", "statementsofcondition", "financialcondition"])
            || contains_any(&role, &["parenthetical", "details", "tables", "policies"])
        {
            at = body_end;
            continue;
        }
        let (mut temp, mut pref, mut nci, mut total) = (false, false, false, false);
        let mut pos = at;
        while let Some(h) = find(&doc[..body_end], b"href=\"", pos) {
            let end = find(doc, b"\"", h + 6).unwrap_or(body_end);
            pos = end + 1;
            let href = &doc[h + 6..end];
            let Some(hash) = href.iter().position(|b| *b == b'#') else { continue };
            let fragment = String::from_utf8_lossy(&href[hash + 1..]);
            let concept = fragment.split_once('_').map_or(&*fragment, |(_, c)| c);
            if concept.ends_with("Abstract") {
                continue;
            }
            // the face carries a balance total; a note role (offsetting, text blocks) does not
            total |= concept == "Assets" || concept == "LiabilitiesAndStockholdersEquity";
            let lower = concept.to_ascii_lowercase();
            temp |= contains_any(&lower, &["temporaryequity", "redeemable", "mezzanine"]);
            pref |= lower.contains("preferred");
            nci |= contains_any(&lower, &["minorityinterest", "noncontrolling"]);
        }
        if total {
            return (true, temp, pref, nci);
        }
        at = body_end;
    }
    (false, false, false, false)
}

#[pyfunction]
pub fn balance_sheet_face(py: Python<'_>, documents: Vec<Vec<u8>>) -> Vec<(bool, bool, bool, bool)> {
    py.detach(|| documents.par_iter().map(|doc| face_of(doc)).collect())
}
