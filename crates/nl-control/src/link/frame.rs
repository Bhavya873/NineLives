//! What every message shares: the header, the checksum and the checks made on them.

use nl_rules::hash::{FNV_OFFSET_BASIS, fnv1a_add_bytes};

use super::wire::{Reader, Writer};

/// The version of the format this build writes and reads.
pub const VERSION: u16 = 1;

/// The first four bytes of every message.
const MAGIC: [u8; 4] = *b"NLCL";
const CHECKSUM_BYTES: usize = 8;

/// What a message holds, as its header says it.
#[derive(Debug, Clone, Copy)]
pub(super) enum Kind {
    State = 1,
    Command = 2,
}

/// When a message was made. A command repeats the stamp of the state it answers.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Stamp {
    /// Counts the state messages sent.
    pub sequence: u64,
    /// Simulated time, in s.
    pub time_s: f64,
}

/// Why a message could not be encoded or decoded.
#[derive(Debug, Clone, PartialEq, thiserror::Error)]
pub enum LinkError {
    #[error("not a control link message: it does not start with \"NLCL\"")]
    NotALinkMessage,

    #[error("unknown control link version {found}: this build reads version {supported}")]
    UnknownVersion { found: u16, supported: u16 },

    #[error("message kind {found}, expected {expected}")]
    WrongKind { found: u16, expected: u16 },

    #[error("message is {found} bytes, expected {expected}")]
    WrongLength { found: usize, expected: usize },

    #[error("broken checksum: the message says {stated:#018x}, its bytes give {computed:#018x}")]
    BadChecksum { stated: u64, computed: u64 },

    #[error("{field} is {found}, it {rule}")]
    BadValue {
        field: &'static str,
        found: u64,
        rule: &'static str,
    },

    #[error("the throttle of nozzle {nozzle} is {found}, it must be 0 to 1")]
    BadThrottle { nozzle: &'static str, found: f32 },

    #[error("{field}: bytes that are not in use must be zero")]
    NotZero { field: &'static str },
}

/// A whole message of `length` bytes: the header, the body `write_body` adds, the checksum.
pub(super) fn seal(
    kind: Kind,
    stamp: Stamp,
    length: usize,
    write_body: impl FnOnce(&mut Writer) -> Result<(), LinkError>,
) -> Result<Vec<u8>, LinkError> {
    let mut writer = Writer::with_capacity(length);
    writer.bytes(&MAGIC);
    writer.u16(VERSION);
    writer.u16(kind as u16);
    writer.u64(stamp.sequence);
    writer.f64(stamp.time_s);
    write_body(&mut writer)?;
    writer.u64(checksum(writer.written()));
    debug_assert_eq!(writer.written().len(), length);
    Ok(writer.into_bytes())
}

/// Checks that `bytes` is an unbroken message of `kind` and `length` in this version, and
/// returns its stamp and a reader at the start of its body.
pub(super) fn open(
    bytes: &[u8],
    kind: Kind,
    length: usize,
) -> Result<(Stamp, Reader<'_>), LinkError> {
    let wrong_length = LinkError::WrongLength {
        found: bytes.len(),
        expected: length,
    };
    let mut reader = Reader::new(bytes, length);
    if reader.array()? != MAGIC {
        return Err(LinkError::NotALinkMessage);
    }
    // The version comes first: another one may lay out everything after it differently.
    let version = reader.u16()?;
    if version != VERSION {
        return Err(LinkError::UnknownVersion {
            found: version,
            supported: VERSION,
        });
    }
    let found_kind = reader.u16()?;
    if found_kind != kind as u16 {
        return Err(LinkError::WrongKind {
            found: found_kind,
            expected: kind as u16,
        });
    }
    if bytes.len() != length {
        return Err(wrong_length);
    }
    let Some((covered, stated)) = bytes.split_last_chunk::<CHECKSUM_BYTES>() else {
        return Err(wrong_length);
    };
    let stated = u64::from_le_bytes(*stated);
    let computed = checksum(covered);
    if stated != computed {
        return Err(LinkError::BadChecksum { stated, computed });
    }
    let stamp = Stamp {
        sequence: reader.u64()?,
        time_s: reader.f64()?,
    };
    Ok((stamp, reader))
}

/// FNV-1a 64 over `bytes`.
fn checksum(bytes: &[u8]) -> u64 {
    fnv1a_add_bytes(FNV_OFFSET_BASIS, bytes)
}
