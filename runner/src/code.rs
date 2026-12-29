//! How a job can end. The meaning of each code is in `docs/formats.md`, section 11.

use serde::Serialize;
use std::fmt;
use std::io::{self, Write};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
pub enum Code {
    #[serde(rename = "ok")]
    Ok,
    #[serde(rename = "B_SIZE")]
    Size,
    #[serde(rename = "B_MODULE")]
    Module,
    #[serde(rename = "B_COMPILE")]
    Compile,
    #[serde(rename = "X_FUEL")]
    Fuel,
    #[serde(rename = "X_MEMORY")]
    Memory,
    #[serde(rename = "X_OUTPUT")]
    Output,
    #[serde(rename = "X_BAD_CALL")]
    BadCall,
    #[serde(rename = "X_TRAP")]
    Trap,
    #[serde(rename = "X_HASH")]
    Hash,
    #[serde(rename = "I_TIMEOUT")]
    Timeout,
    #[serde(rename = "I_STACK")]
    Stack,
    #[serde(rename = "I_HOST")]
    Host,
}

impl fmt::Display for Code {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.serialize(f)
    }
}

/// An error whose code is already known. All others are the fault of this machine.
#[derive(Debug)]
pub struct Stop(pub Code);

impl fmt::Display for Stop {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.0.fmt(f)
    }
}

impl std::error::Error for Stop {}

/// Writes one line to the log. The text can hold names out of a stranger's module, so it is cut
/// and escaped. A log that is gone must not change how a job ends.
pub fn log(text: impl fmt::Display) {
    let line: String = text.to_string().chars().take(500).flat_map(char::escape_debug).collect();
    let _ = writeln!(io::stderr(), "{line}");
}
