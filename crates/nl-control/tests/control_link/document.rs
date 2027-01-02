//! Reads the tables of `docs/control-link.md`.

use std::collections::HashMap;
use std::sync::LazyLock;

// Read as the test runs: a file `include_str!`d under crates/ counts as part of the built
// Python module (python/tests/test_check_script.py).
static DOCUMENT: LazyLock<String> = LazyLock::new(|| {
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/../../docs/control-link.md");
    std::fs::read_to_string(path).unwrap_or_else(|error| panic!("{path}: {error}"))
});

/// One row of a table that places a value in a message.
pub struct Row {
    /// The heading the table stands under.
    pub section: &'static str,
    pub offset: usize,
    pub type_name: &'static str,
    pub name: &'static str,
    cells: HashMap<&'static str, &'static str>,
}

impl Row {
    /// The cell under the column called `column`, if this row's table has it.
    pub fn cell(&self, column: &str) -> Option<&'static str> {
        self.cells.get(column).copied()
    }

    /// The bytes the value in the column `example` stands for.
    pub fn bytes_of(&self, example: &str) -> Option<Vec<u8>> {
        let value = self.cell(example)?;
        let (base, count) = match self.type_name.split_once('[') {
            Some((base, count)) => (base, count.trim_end_matches(']').parse().unwrap()),
            None => (self.type_name, 1),
        };
        if base == "bytes" {
            return Some(value.as_bytes().to_vec());
        }
        let mut items: Vec<&str> = value.split(", ").collect();
        if items.last() == Some(&"0…") {
            items.pop();
            items.resize(count, "0");
        }
        assert_eq!(items.len(), count, "{}: {value}", self.name);
        Some(items.iter().flat_map(|item| encode(base, item)).collect())
    }
}

fn encode(type_name: &str, value: &str) -> Vec<u8> {
    match type_name {
        "u8" => value.parse::<u8>().unwrap().to_le_bytes().to_vec(),
        "i8" => value.parse::<i8>().unwrap().to_le_bytes().to_vec(),
        "u16" => value.parse::<u16>().unwrap().to_le_bytes().to_vec(),
        "u64" => match value.strip_prefix("0x") {
            Some(hex) => u64::from_str_radix(hex, 16).unwrap(),
            None => value.parse().unwrap(),
        }
        .to_le_bytes()
        .to_vec(),
        "f32" => value.parse::<f32>().unwrap().to_le_bytes().to_vec(),
        "f64" => value.parse::<f64>().unwrap().to_le_bytes().to_vec(),
        other => panic!("the document uses an unknown type: {other}"),
    }
}

/// Every row of every table whose first column is `offset`, in document order.
pub fn rows() -> Vec<Row> {
    let mut rows = Vec::new();
    let mut section = "";
    let mut columns: Vec<&str> = Vec::new();
    for line in text().lines() {
        if line.starts_with('#') {
            section = line.trim_start_matches('#').trim();
        }
        let Some(cells) = table_cells(line) else {
            columns.clear();
            continue;
        };
        if cells[0] == "offset" {
            columns = cells;
        } else if !columns.is_empty() && !cells[0].starts_with("---") {
            let cells: HashMap<_, _> = columns.iter().copied().zip(cells).collect();
            rows.push(Row {
                section,
                offset: cells["offset"].parse().unwrap(),
                type_name: cells["type"].trim_matches('`'),
                name: cells["name"].trim_matches('`'),
                cells,
            });
        }
    }
    rows
}

/// The cells of a table line; None for any other line.
fn table_cells(line: &'static str) -> Option<Vec<&'static str>> {
    let inner = line.strip_prefix('|')?.strip_suffix('|')?;
    Some(inner.split('|').map(str::trim).collect())
}

/// The whole text, for what is not in a table of offsets.
pub fn text() -> &'static str {
    &DOCUMENT
}
