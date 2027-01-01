//! The moments file: one moment's JSON per line, only ever appended to. A moment is on
//! disk before `add` returns, one writer at a time.

use std::collections::HashSet;
use std::fs::{File, OpenOptions};
use std::io::{self, Read, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, MutexGuard, PoisonError};

use nl_rules::play_moment::{PlayMoment, PlayMomentError};

/// The open file and what it holds.
pub struct Store {
    inner: Mutex<Inner>,
    path: PathBuf,
    max_moments: usize,
    loaded: LoadReport,
}

struct Inner {
    file: File,
    /// Ids of the lines this build can read.
    ids: HashSet<String>,
    /// Every line in the file, whether or not this build can read it.
    lines: usize,
    /// The file's length in bytes, all of it whole lines.
    length: u64,
    /// Set when a failed write could not be undone; nothing more is written.
    broken: bool,
}

/// What `Store::open` found.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct LoadReport {
    /// Moments this build can read.
    pub current: usize,
    /// Moments from a build with different physics: kept, but not checkable.
    pub old_physics: usize,
    /// Other lines that fail the checks: kept, never used.
    pub unreadable: usize,
    /// Bytes of a half-written last line that were cut off.
    pub torn_bytes: usize,
}

/// What `Store::add` did.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Added {
    /// Written to disk.
    Stored,
    /// Already in the file.
    Known,
    /// The file holds as many moments as it may.
    Full,
}

/// The moments file cannot be read or written.
#[derive(Debug, thiserror::Error)]
#[error("moments file {}: {source}", path.display())]
pub struct StoreError {
    path: PathBuf,
    source: io::Error,
}

impl Store {
    /// Opens or creates the file at `path`, cuts off a torn last line and reads the ids.
    pub fn open(path: &Path, max_moments: usize) -> Result<Store, StoreError> {
        let (inner, loaded) = load(path).map_err(|source| StoreError {
            path: path.to_path_buf(),
            source,
        })?;
        Ok(Store {
            inner: Mutex::new(inner),
            path: path.to_path_buf(),
            max_moments,
            loaded,
        })
    }

    /// What was found in the file at start.
    pub fn loaded(&self) -> LoadReport {
        self.loaded
    }

    /// What adding the moment `id` would do now, without writing.
    pub fn check(&self, id: &str) -> Added {
        self.status(&self.lock(), id)
    }

    /// Appends `moment` unless it is known or the file is full. It is on disk when this
    /// returns `Stored`.
    pub fn add(&self, moment: &PlayMoment) -> Result<Added, StoreError> {
        let id = moment.id();
        let mut inner = self.lock();
        let status = self.status(&inner, &id);
        if status == Added::Stored {
            inner
                .append(&moment.to_json())
                .map_err(|source| self.error(source))?;
            inner.ids.insert(id);
        }
        Ok(status)
    }

    /// The whole file: every stored moment, one per line.
    pub fn contents(&self) -> Result<Vec<u8>, StoreError> {
        // Locked, so a half-written line is never read.
        let _inner = self.lock();
        std::fs::read(&self.path).map_err(|source| self.error(source))
    }

    fn status(&self, inner: &Inner, id: &str) -> Added {
        if inner.ids.contains(id) {
            Added::Known
        } else if inner.lines >= self.max_moments {
            Added::Full
        } else {
            Added::Stored
        }
    }

    fn error(&self, source: io::Error) -> StoreError {
        StoreError {
            path: self.path.clone(),
            source,
        }
    }

    fn lock(&self) -> MutexGuard<'_, Inner> {
        // A panic while locked leaves `Inner` usable: it changes only after a whole write.
        self.inner.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

impl Inner {
    /// Writes `line` and waits for the disk.
    fn append(&mut self, line: &str) -> io::Result<()> {
        self.append_with(line, |file, bytes| {
            file.write_all(bytes).and_then(|()| file.sync_data())
        })
    }

    /// `append` with the write itself passed in, so that tests can make it fail. A failed
    /// write is cut off again, so the next one does not continue a half line.
    fn append_with(
        &mut self,
        line: &str,
        write: impl FnOnce(&mut File, &[u8]) -> io::Result<()>,
    ) -> io::Result<()> {
        if self.broken {
            return Err(io::Error::other("an earlier write failed; restart"));
        }
        let text = format!("{line}\n");
        if let Err(error) = write(&mut self.file, text.as_bytes()) {
            self.broken = self.file.set_len(self.length).is_err();
            return Err(error);
        }
        self.length += text.len() as u64;
        self.lines += 1;
        Ok(())
    }
}

/// Opens the file and reads it line by line.
fn load(path: &Path) -> io::Result<(Inner, LoadReport)> {
    let folder = match path.parent() {
        Some(parent) if !parent.as_os_str().is_empty() => parent,
        _ => Path::new("."),
    };
    std::fs::create_dir_all(folder)?;
    let mut file = OpenOptions::new()
        .read(true)
        .append(true)
        .create(true)
        .mode(0o600)
        .open(path)?;
    // So that a new file's name survives a crash too.
    File::open(folder)?.sync_all()?;

    let mut bytes = Vec::new();
    file.read_to_end(&mut bytes)?;
    let whole = bytes
        .iter()
        .rposition(|&byte| byte == b'\n')
        .map_or(0, |end| end + 1);
    let mut report = LoadReport {
        torn_bytes: bytes.len() - whole,
        ..LoadReport::default()
    };
    if report.torn_bytes > 0 {
        file.set_len(whole as u64)?;
        file.sync_all()?;
    }

    let mut ids = HashSet::new();
    let mut lines = 0;
    for line in bytes[..whole].split_inclusive(|&byte| byte == b'\n') {
        lines += 1;
        let text = std::str::from_utf8(line).unwrap_or_default();
        match PlayMoment::from_json(text.trim_end()) {
            Ok(moment) => {
                ids.insert(moment.id());
                report.current += 1;
            }
            Err(PlayMomentError::Field {
                field: "physics_hash",
                ..
            }) => report.old_physics += 1,
            Err(_) => report.unreadable += 1,
        }
    }
    let inner = Inner {
        file,
        ids,
        lines,
        length: whole as u64,
        broken: false,
    };
    Ok((inner, report))
}

#[cfg(test)]
mod tests {
    // Test helpers may panic on bad setup; that is a test failure, not a library bug.
    #![allow(clippy::unwrap_used)]
    use super::*;

    /// An open, empty store in its own folder.
    fn empty(name: &str) -> (PathBuf, Store) {
        let folder = std::env::temp_dir().join(format!("nl-store-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&folder);
        let store = Store::open(&folder.join("moments.jsonl"), 10).unwrap();
        (folder, store)
    }

    /// A disk that takes half of the line and then fails.
    fn half_then_fail(file: &mut File, bytes: &[u8]) -> io::Result<()> {
        file.write_all(&bytes[..bytes.len() / 2])?;
        Err(io::Error::from(io::ErrorKind::StorageFull))
    }

    #[test]
    fn a_failed_write_is_cut_off_and_the_next_one_starts_a_clean_line() {
        let (folder, store) = empty("rollback");
        store.lock().append("first").unwrap();

        let failed = store.lock().append_with("lost line", half_then_fail);
        store.lock().append("second").unwrap();

        assert_eq!(failed.unwrap_err().kind(), io::ErrorKind::StorageFull);
        assert_eq!(store.contents().unwrap(), b"first\nsecond\n");
        assert_eq!(store.lock().lines, 2);
        std::fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn a_failed_write_that_cannot_be_cut_off_stops_all_writing() {
        let (folder, store) = empty("broken");
        // A handle that may only read refuses both the write and the cut.
        store.lock().file = File::open(&store.path).unwrap();

        let failed = store.lock().append("first");
        let refused = store.lock().append("second");

        assert!(failed.is_err());
        assert!(refused.unwrap_err().to_string().contains("restart"));
        std::fs::remove_dir_all(folder).unwrap();
    }
}
