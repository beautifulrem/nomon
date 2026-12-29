//! The tree stream: for each file its path, a zero byte, its size in decimal digits, a line break,
//! its content.
use alloc::string::String;
use alloc::vec::Vec;
use alloc::{borrow::ToOwned, format};

use crate::{Error, Input, Result};

const MAX_PATH: usize = 1024;
/// A path, the zero byte, the 20 digits of the largest size, the line break.
const MAX_HEADER: usize = MAX_PATH + 22;

/// One file of a tree stream.
#[derive(Debug, PartialEq, Eq)]
pub struct File {
    pub path: String,
    /// Where its content begins in the stream.
    pub start: u64,
    pub size: u64,
}

/// What stands before the content of a file. A tree is written as header and content of each file,
/// in the order of the bytes of their paths.
///
/// A module that calls this carries the code that formats numbers, about 5 KB. An unpacker that
/// only copies headers from the old tree or the patch stays without it.
pub fn header(path: &str, size: u64) -> String {
    format!("{path}\0{size}\n")
}

/// The files of the tree in `input`, in the order of the stream.
pub fn files(input: Input) -> Result<Vec<File>> {
    let (mut files, mut at) = (Vec::new(), 0);
    while at < input.len() {
        let mut bytes = [0; MAX_HEADER];
        let count = input.read(at, &mut bytes);
        let (path, size, length) = parse(&bytes[..count]).ok_or(Error::Tree)?;
        let start = at + length as u64;
        if size > input.len() - start {
            return Err(Error::Tree);
        }
        at = start + size;
        files.push(File { path, start, size });
    }
    Ok(files)
}

/// Path, size of the content and length of the header that `bytes` begins with.
fn parse(bytes: &[u8]) -> Option<(String, u64, usize)> {
    let zero = bytes.iter().position(|&byte| byte == 0)?;
    let line = zero + bytes[zero..].iter().position(|&byte| byte == b'\n')?;
    let path = str::from_utf8(&bytes[..zero]).ok()?;
    let digits = &bytes[zero + 1..line];
    // A size has only one spelling, the one of `header`: digits alone, and no zero before another.
    // It is read by hand, because the code that formats numbers would double a small unpacker.
    let exact = digits.len() == 1 || digits.first().is_some_and(|&first| first != b'0');
    let size = digits.iter().try_fold(0u64, |size, &digit| {
        let digit = digit.checked_sub(b'0').filter(|&digit| digit < 10)?;
        size.checked_mul(10)?.checked_add(digit.into())
    })?;
    (exact && (1..=MAX_PATH).contains(&path.len())).then(|| (path.to_owned(), size, line + 1))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::native::run;
    use crate::{NEW, OLD, write};

    /// Reads the tree in the first input and writes it again, file by file.
    fn copy() -> Result<()> {
        for file in files(OLD)? {
            write(header(&file.path, file.size).as_bytes());
            let mut content = alloc::vec![0; file.size as usize];
            assert_eq!(OLD.read(file.start, &mut content), content.len());
            write(&content);
        }
        assert!(NEW.is_empty());
        Ok(())
    }

    #[test]
    fn a_tree_survives_reading_and_writing() {
        let long = "d/".repeat(MAX_PATH / 2);
        for files in [
            &[][..],
            &[("bf16", &b"\x00\x3f\x80\x3f"[..])],
            &[("a", b""), ("a/\n b", b"\n\0\n"), ("a\u{e9}", b"1\x002\n"), (&long, b"end")],
        ] {
            let mut stream = Vec::new();
            for (path, content) in files {
                stream.extend_from_slice(header(path, content.len() as u64).as_bytes());
                stream.extend_from_slice(content);
            }
            assert_eq!(run(copy, &stream, b"").unwrap(), stream);
        }
    }

    #[test]
    fn what_is_no_tree_is_refused() {
        let long = header(&"p".repeat(MAX_PATH + 1), 0);
        for stream in [
            &b"\x001\nx"[..],
            b"a",
            b"a\0",
            b"a\x001",
            b"a\0\n",
            b"a\x002\nx",
            b"a\x0001\nx",
            b"a\0+1\nx",
            b"a\0-1\nx",
            b"a\x0018446744073709551616\n",
            b"a\x0018446744073709551615\nx",
            b"\xff\x001\nx",
            b"a\x001\nxb",
            long.as_bytes(),
        ] {
            assert_eq!(run(copy, stream, b""), Err(Error::Tree), "{stream:?}");
        }
    }
}
