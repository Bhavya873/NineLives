//! Little-endian values written and read one after another, with no padding.

use nl_rules::conventions::WHEEL_COUNT;

use super::frame::LinkError;

/// Builds a message front to back.
pub(super) struct Writer {
    bytes: Vec<u8>,
}

impl Writer {
    pub fn with_capacity(length: usize) -> Writer {
        Writer {
            bytes: Vec::with_capacity(length),
        }
    }

    pub fn written(&self) -> &[u8] {
        &self.bytes
    }

    pub fn into_bytes(self) -> Vec<u8> {
        self.bytes
    }

    pub fn bytes(&mut self, values: &[u8]) {
        self.bytes.extend_from_slice(values);
    }

    pub fn u8(&mut self, value: u8) {
        self.bytes.push(value);
    }

    pub fn u16(&mut self, value: u16) {
        self.bytes(&value.to_le_bytes());
    }

    pub fn u64(&mut self, value: u64) {
        self.bytes(&value.to_le_bytes());
    }

    pub fn f32(&mut self, value: f32) {
        self.bytes(&value.to_le_bytes());
    }

    pub fn f64(&mut self, value: f64) {
        self.bytes(&value.to_le_bytes());
    }

    pub fn f32s(&mut self, values: &[f32]) {
        for value in values {
            self.f32(*value);
        }
    }

    /// One byte, 0 or 1.
    pub fn flag(&mut self, value: bool) {
        self.u8(u8::from(value));
    }

    /// One byte holding a number of wheels.
    pub fn wheel_count(&mut self, field: &'static str, count: usize) -> Result<(), LinkError> {
        self.u8(checked_wheel_count(field, count)?);
        Ok(())
    }

    pub fn zeros(&mut self, length: usize) {
        self.bytes.resize(self.bytes.len() + length, 0);
    }

    /// A flag, then the part; `length` zero bytes in its place when there is none.
    pub fn optional<T>(
        &mut self,
        part: Option<&T>,
        length: usize,
        write: impl FnOnce(&mut Writer, &T) -> Result<(), LinkError>,
    ) -> Result<(), LinkError> {
        self.flag(part.is_some());
        match part {
            Some(part) => write(self, part),
            None => {
                self.zeros(length);
                Ok(())
            }
        }
    }
}

/// Reads a message front to back.
pub(super) struct Reader<'a> {
    rest: &'a [u8],
    /// For the error when the message ends early.
    found: usize,
    expected: usize,
}

impl<'a> Reader<'a> {
    pub fn new(bytes: &'a [u8], expected: usize) -> Reader<'a> {
        Reader {
            rest: bytes,
            found: bytes.len(),
            expected,
        }
    }

    fn take(&mut self, length: usize) -> Result<&'a [u8], LinkError> {
        let (taken, rest) = self.rest.split_at_checked(length).ok_or(self.cut_short())?;
        self.rest = rest;
        Ok(taken)
    }

    fn cut_short(&self) -> LinkError {
        LinkError::WrongLength {
            found: self.found,
            expected: self.expected,
        }
    }

    pub fn array<const N: usize>(&mut self) -> Result<[u8; N], LinkError> {
        let mut array = [0; N];
        array.copy_from_slice(self.take(N)?);
        Ok(array)
    }

    pub fn u8(&mut self) -> Result<u8, LinkError> {
        Ok(u8::from_le_bytes(self.array()?))
    }

    pub fn u16(&mut self) -> Result<u16, LinkError> {
        Ok(u16::from_le_bytes(self.array()?))
    }

    pub fn u64(&mut self) -> Result<u64, LinkError> {
        Ok(u64::from_le_bytes(self.array()?))
    }

    pub fn f32(&mut self) -> Result<f32, LinkError> {
        Ok(f32::from_le_bytes(self.array()?))
    }

    pub fn f64(&mut self) -> Result<f64, LinkError> {
        Ok(f64::from_le_bytes(self.array()?))
    }

    pub fn f32s<const N: usize>(&mut self) -> Result<[f32; N], LinkError> {
        let mut values = [0.0; N];
        for value in &mut values {
            *value = self.f32()?;
        }
        Ok(values)
    }

    pub fn flag(&mut self, field: &'static str) -> Result<bool, LinkError> {
        match self.u8()? {
            0 => Ok(false),
            1 => Ok(true),
            other => Err(LinkError::BadValue {
                field,
                found: u64::from(other),
                rule: "must be 0 or 1",
            }),
        }
    }

    pub fn wheel_count(&mut self, field: &'static str) -> Result<usize, LinkError> {
        let count = usize::from(self.u8()?);
        checked_wheel_count(field, count)?;
        Ok(count)
    }

    pub fn zeros(&mut self, field: &'static str, length: usize) -> Result<(), LinkError> {
        if self.take(length)?.iter().any(|byte| *byte != 0) {
            return Err(LinkError::NotZero { field });
        }
        Ok(())
    }

    /// A part written by `Writer::optional`.
    pub fn optional<T>(
        &mut self,
        flag_field: &'static str,
        length: usize,
        read: impl FnOnce(&mut Reader<'a>) -> Result<T, LinkError>,
    ) -> Result<Option<T>, LinkError> {
        if self.flag(flag_field)? {
            return read(self).map(Some);
        }
        self.zeros(flag_field, length)?;
        Ok(None)
    }
}

/// `count` as its byte, refused above the number of wheels.
fn checked_wheel_count(field: &'static str, count: usize) -> Result<u8, LinkError> {
    match u8::try_from(count) {
        Ok(byte) if count <= WHEEL_COUNT => Ok(byte),
        _ => Err(LinkError::BadValue {
            field,
            found: count as u64,
            rule: "must be a number of wheels, 0 to 4",
        }),
    }
}
