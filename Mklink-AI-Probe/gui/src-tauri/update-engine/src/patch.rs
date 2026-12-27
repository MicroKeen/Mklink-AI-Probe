//! Offset copies plus literals. NSIS compresses the literal runs and signs the
//! entire executable via the existing Tauri release process.
use super::inventory::fail;
use std::{collections::HashMap, io};

const BLOCK: usize = 64;
const LITERAL: u32 = u32::MAX;
const LIMIT: usize = 256 * 1024 * 1024;

fn emit(out: &mut Vec<u8>, offset: u32, data: &[u8]) {
    if data.is_empty() {
        return;
    }
    out.extend(offset.to_le_bytes());
    out.extend((data.len() as u32).to_le_bytes());
    if offset == LITERAL {
        out.extend(data);
    }
}

pub fn encode(base: &[u8], new: &[u8]) -> io::Result<Vec<u8>> {
    if base.len().max(new.len()) > LIMIT {
        return Err(fail("Binary too large for patch"));
    }
    let mut index = HashMap::new();
    for (i, chunk) in base.chunks_exact(BLOCK).enumerate() {
        index.entry(chunk).or_insert(i * BLOCK);
    }
    let mut out = (new.len() as u32).to_le_bytes().to_vec();
    let (mut pos, mut start) = (0, 0);
    while pos + BLOCK <= new.len() {
        if let Some(&offset) = index.get(&new[pos..pos + BLOCK]) {
            emit(&mut out, LITERAL, &new[start..pos]);
            let mut len = BLOCK;
            while pos + len < new.len()
                && offset + len < base.len()
                && new[pos + len] == base[offset + len]
            {
                len += 1;
            }
            emit(&mut out, offset as u32, &new[pos..pos + len]);
            pos += len;
            start = pos;
        } else {
            pos += 1;
        }
    }
    emit(&mut out, LITERAL, &new[start..]);
    Ok(out)
}

fn take<'a>(source: &mut &'a [u8], n: usize) -> io::Result<&'a [u8]> {
    let (head, rest) = source
        .split_at_checked(n)
        .ok_or_else(|| fail("Truncated patch"))?;
    *source = rest;
    Ok(head)
}

fn word(source: &mut &[u8]) -> io::Result<usize> {
    Ok(u32::from_le_bytes(take(source, 4)?.try_into().unwrap()) as usize)
}

pub fn decode(base: &[u8], mut delta: &[u8]) -> io::Result<Vec<u8>> {
    let len = word(&mut delta)?;
    if len > LIMIT {
        return Err(fail("Oversized patch"));
    }
    let mut out = Vec::with_capacity(len);
    while !delta.is_empty() {
        let offset = word(&mut delta)?;
        let n = word(&mut delta)?;
        if n == 0 || n > len - out.len() {
            return Err(fail("Invalid patch length"));
        }
        let data = if offset == LITERAL as usize {
            take(&mut delta, n)?
        } else {
            base.get(offset..offset + n)
                .ok_or_else(|| fail("Invalid patch offset"))?
        };
        out.extend(data);
    }
    if out.len() != len {
        return Err(fail("Incomplete patch"));
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn moved_bytes_and_corruption() {
        let base = (0..8192).map(|x| (x % 251) as u8).collect::<Vec<_>>();
        let new = [&b"new"[..], &base[64..], b"tail"].concat();
        let delta = encode(&base, &new).unwrap();
        assert!(delta.len() < 100);
        assert_eq!(decode(&base, &delta).unwrap(), new);
        assert!(decode(&base, &delta[..delta.len() - 1]).is_err());
        assert!(decode(&[], &delta).is_err());
        assert!(decode(&base, &[255; 4]).is_err());
    }
}
