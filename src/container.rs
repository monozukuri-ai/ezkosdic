use std::io::{Cursor, Read};

use cab::{Cabinet, CompressionType};

use crate::{Error, Result, MAX_FILE_BYTES, MAX_HEADER_BYTES};

pub(crate) struct Input {
    pub stp: Vec<u8>,
    pub member: Option<String>,
    pub tail: Vec<u8>,
}

fn invalid(message: impl ToString) -> Error {
    Error::Cabinet(message.to_string())
}

fn le16(bytes: &[u8], at: usize) -> Result<usize> {
    let p = bytes
        .get(at..at + 2)
        .ok_or_else(|| invalid("truncated header"))?;
    Ok(u16::from_le_bytes([p[0], p[1]]) as usize)
}

fn le32(bytes: &[u8], at: usize) -> Result<usize> {
    let p = bytes
        .get(at..at + 4)
        .ok_or_else(|| invalid("truncated header"))?;
    Ok(u32::from_le_bytes([p[0], p[1], p[2], p[3]]) as usize)
}

// Check the single-member MSZIP profile before handing the bounded slice to
// cab. In particular a forged file offset or size must not make the reader
// seek across a long stream of compressed blocks or ignore an extra block.
fn profile(bytes: &[u8]) -> Result<usize> {
    if le16(bytes, 26)? != 1 || le16(bytes, 28)? != 1 {
        return Err(invalid("expected one folder and one STP member"));
    }
    let flags = le16(bytes, 30)?;
    if flags & !4 != 0 || le16(bytes, 34)? != 0 {
        return Err(invalid("split or unsupported cabinet"));
    }
    let (folder, folder_extra, block_extra) = if flags & 4 != 0 {
        let size = le16(bytes, 36)?;
        let reserved = le16(bytes, 38)?;
        (40 + size, reserved & 255, reserved >> 8)
    } else {
        (36, 0, 0)
    };
    let file = le32(bytes, 16)?;
    if file < folder + 8 + folder_extra || file >= bytes.len() {
        return Err(invalid("invalid file table offset"));
    }
    if le16(bytes, folder + 6)? != 1 {
        return Err(invalid("only MSZIP compression is supported"));
    }
    let size = le32(bytes, file)?;
    if size > MAX_FILE_BYTES {
        return Err(Error::Limit("expanded STP size"));
    }
    if le32(bytes, file + 4)? != 0 || le16(bytes, file + 8)? != 0 {
        return Err(invalid("invalid member offset or folder"));
    }
    let mut at = le32(bytes, folder)?;
    let mut total = 0;
    let names = bytes
        .get(file + 16..at)
        .ok_or_else(|| invalid("invalid data offset"))?;
    if !names.iter().take(1024).any(|&b| b == 0) {
        return Err(invalid("invalid member name"));
    }
    for _ in 0..le16(bytes, folder + 4)? {
        let compressed = le16(bytes, at + 4)?;
        let expanded = le16(bytes, at + 6)?;
        if !(1..=32768).contains(&expanded) || compressed < 2 {
            return Err(invalid("invalid MSZIP block size"));
        }
        total += expanded;
        at += 8 + block_extra + compressed;
        if total > size || at > bytes.len() {
            return Err(invalid("block exceeds declared size"));
        }
    }
    if at != bytes.len() || total != size {
        return Err(invalid("inconsistent member or cabinet size"));
    }
    Ok(size)
}

pub(crate) fn open(mut data: Vec<u8>) -> Result<Input> {
    if data.len() > MAX_FILE_BYTES {
        return Err(Error::Limit("input size"));
    }
    if !data.starts_with(b"MSCF") {
        return Ok(Input {
            stp: data,
            member: None,
            tail: vec![],
        });
    }
    let cb = le32(&data, 8)?;
    if !(36..=data.len()).contains(&cb) {
        return Err(invalid("invalid cbCabinet"));
    }
    if data.len() - cb > MAX_HEADER_BYTES {
        return Err(Error::Limit("cabinet trailer"));
    }
    let tail = data.split_off(cb);
    let size = profile(&data)?;
    let mut cabinet = Cabinet::new(Cursor::new(&data)).map_err(invalid)?;
    let folder = cabinet
        .folder_entries()
        .next()
        .ok_or_else(|| invalid("no folder"))?;
    if !matches!(folder.compression_type(), CompressionType::MsZip) {
        return Err(invalid("only MSZIP compression is supported"));
    }
    let file = folder
        .file_entries()
        .next()
        .ok_or_else(|| invalid("empty cabinet"))?;
    let name = file.name().to_owned();
    if !name.to_ascii_lowercase().ends_with(".stp") || name.contains(['/', '\\', ':']) {
        return Err(invalid("expected a local STP member name"));
    }
    let mut stp = Vec::with_capacity(size.min(1024 * 1024));
    cabinet
        .read_file(&name)
        .map_err(invalid)?
        .take(size as u64 + 1)
        .read_to_end(&mut stp)
        .map_err(invalid)?;
    if stp.len() != size {
        return Err(invalid("truncated STP member"));
    }
    Ok(Input {
        stp,
        member: Some(name),
        tail,
    })
}
