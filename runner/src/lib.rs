//! Shared internals of `nomon-runner`, exposed so standalone drill and fuzz binaries
//! test the exact validation, weight, and Wasmtime compilation code of the runner.

pub mod canonical;
pub mod code;
pub mod codec;
pub mod engine;
pub mod host;
pub mod job;
pub mod probe;
pub mod weight;

/// Written by `build.rs`.
pub mod facts {
    include!(concat!(env!("OUT_DIR"), "/facts.rs"));
}
