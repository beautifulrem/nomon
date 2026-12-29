//! JSON in its one allowed form (`docs/formats.md`, section 1): sorted keys, no spaces, and
//! nothing that could be written in two ways.

use serde::de::DeserializeOwned;
use serde_json::Value;
use wasmtime::{Result, ensure};

pub fn read<T: DeserializeOwned>(bytes: &[u8]) -> Result<T> {
    let value: Value = serde_json::from_slice(bytes)?;
    // The map behind `Value` is sorted and keeps one of two equal keys.
    ensure!(value.to_string().as_bytes() == bytes, "the JSON is not in canonical form");
    Ok(serde_json::from_value(value)?)
}
