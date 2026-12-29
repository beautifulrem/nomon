//! The Wasmtime settings of `docs/engine.md`, section 3, and the price of all work.

use crate::canonical;
use crate::facts::MAX_STACK_BYTES;
use serde::Deserialize;
use serde_json::{Map, Value};
use sha2::{Digest, Sha256};
use wasmtime::wasmparser::WasmFeatures;
use wasmtime::{
    Config, Engine, OperatorCost, OptLevel, Result, VariableOperatorCost, ensure, format_err,
};

/// `docs/formats.md`, section 8. The hash of these bytes is part of the rules.
const FUEL_JSON: &str = include_str!("../fuel.json");

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct FuelTable {
    pub host: HostPrice,
    memory_grow_page: u8,
    ops: Map<String, Value>,
    #[serde(rename = "v")]
    _version: u8,
}

#[derive(Clone, Copy, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct HostPrice {
    pub byte: u64,
    pub call: u64,
}

pub fn fuel_table() -> FuelTable {
    canonical::read(FUEL_JSON.as_bytes()).expect("a test reads the table")
}

pub fn fuel_table_hash() -> String {
    let mut hash = Sha256::new_with_prefix("nomon:fuel:1\n");
    hash.update(FUEL_JSON);
    format!("{:x}", hash.finalize())
}

/// The release that SBX-01 pins, and all that a module may use.
const PINNED: &str = "48.0.12";
const FEATURES: [&str; 8] = [
    "MUTABLE_GLOBAL",
    "SATURATING_FLOAT_TO_INT",
    "SIGN_EXTENSION",
    "REFERENCE_TYPES",
    "MULTI_VALUE",
    "BULK_MEMORY",
    "SIMD",
    "FLOATS",
];

/// WebAssembly 2.0 without references to host objects, and nothing newer.
pub fn features() -> WasmFeatures {
    WasmFeatures::WASM2.difference(WasmFeatures::GC_TYPES)
}

pub fn feature_names() -> Vec<&'static str> {
    features().iter_names().map(|(name, _)| name).collect()
}

/// What this build has, or why it must not run a job: another engine or another list of
/// features decides other results, and nobody would see it.
pub fn pinned(wasmtime: &str, features: &[&str]) -> Result<String> {
    let found = format!("Wasmtime {wasmtime} with {}", features.join(", "));
    ensure!(
        wasmtime == PINNED && features == FEATURES,
        "this build has {found}, and the rules name Wasmtime {PINNED} with {}",
        FEATURES.join(", ")
    );
    Ok(found)
}

/// The level x86-64-v3, in the names of Cranelift: Intel Core since 2013, AMD since 2015.
#[cfg(target_arch = "x86_64")]
const X86_64_V3: [&str; 12] = [
    "has_cmpxchg16b",
    "has_sse3",
    "has_ssse3",
    "has_sse41",
    "has_sse42",
    "has_popcnt",
    "has_avx",
    "has_avx2",
    "has_fma",
    "has_bmi1",
    "has_bmi2",
    "has_lzcnt",
];

pub fn engine() -> Result<Engine> {
    let mut config = Config::new();
    // The engine writes other machine code for a processor that has more, AVX-512 for one. With a
    // target of our own it asks no processor, so every x86-64 host compiles the same code at the
    // same cost. On arm64 a processor can only add a shorter dot product: nothing to pin.
    #[cfg(target_arch = "x86_64")]
    {
        config.target(crate::facts::TARGET)?;
        for flag in X86_64_V3 {
            // SAFETY: the engine checks each one and does not start on a processor without it.
            unsafe { config.cranelift_flag_enable(flag) };
        }
    }
    config
        .wasm_features(WasmFeatures::all(), false)
        .wasm_features(features(), true)
        .consume_fuel(true)
        .operator_cost(operator_cost(&fuel_table())?)
        .cranelift_nan_canonicalization(true)
        // The optimiser is the part of the compiler whose time grows with the square of what a
        // stranger sends, and our codecs run as fast without it (`research/runner`).
        .cranelift_opt_level(OptLevel::None)
        .memory_init_cow(false)
        .memory_reservation(1 << 32)
        .memory_may_move(false)
        // A trace would carry names that a stranger chose into our logs.
        .wasm_backtrace_max_frames(None)
        .generate_address_map(false)
        .max_wasm_stack(MAX_STACK_BYTES as usize)
        // Unused, but it must not be smaller than the stack itself.
        .async_stack_size(MAX_STACK_BYTES as usize);
    Engine::new(&config)
}

fn operator_cost(table: &FuelTable) -> Result<OperatorCost> {
    let mut cost = serde_json::to_value(OperatorCost::default())?;
    let all = cost.as_object_mut().expect("a struct is an object");
    // What is not in the table is refused by the validator before it could cost anything.
    for price in all.values_mut().filter(|price| price.is_number()) {
        *price = u8::MAX.into();
    }
    for (name, price) in &table.ops {
        let slot = all.get_mut(name).ok_or_else(|| format_err!("unknown operator {name}"))?;
        *slot = price.clone();
    }
    let mut cost: OperatorCost = serde_json::from_value(cost)?;
    // Written out, so that another default in a later Wasmtime changes nothing here.
    cost.variable = VariableOperatorCost {
        memory_grow_per_page: table.memory_grow_page,
        memory_copy_per_byte: 1,
        memory_fill_per_byte: 1,
        memory_init_per_byte: 1,
        table_copy_per_element: 1,
        table_fill_per_element: 1,
        table_grow_per_element: 1,
        table_init_per_element: 1,
        // Prices of arrays, which belong to a feature that is off.
        ..cost.variable
    };
    Ok(cost)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    /// Our table: every operator that `features` allows at the price that Wasmtime gives it,
    /// with these changes.
    fn written_out() -> String {
        macro_rules! operators {
            ($(@$proposal:ident $op:ident $({ $($arg:ident: $ty:ty),* })? => $visit:ident ($($ann:tt)*) )*) => {
                [$((stringify!($proposal), stringify!($op))),*]
            };
        }
        let mut default = serde_json::to_value(OperatorCost::default()).unwrap();
        let ops = default.as_object_mut().unwrap();
        for (proposal, op) in wasmtime::wasmparser::for_each_operator!(operators) {
            let feature = WasmFeatures::from_name(&proposal.to_uppercase());
            if proposal != "mvp" && !features().contains(feature.unwrap_or(WasmFeatures::all())) {
                ops.remove(op);
            }
        }
        ops.remove("variable");
        let host = json!({"byte": 1, "call": 100});
        json!({"host": host, "memory_grow_page": 255, "ops": ops, "v": 1}).to_string()
    }

    #[test]
    fn the_fuel_table_is_the_default_with_our_changes() {
        let (expected, file) = (written_out(), concat!(env!("OUT_DIR"), "/fuel.json"));
        std::fs::write(file, &expected).unwrap();
        assert!(FUEL_JSON == expected, "fuel.json differs from {file}");
    }

    /// SBX-01: one release and one list of features, and a build with anything else refuses.
    #[test]
    fn only_the_pinned_engine_and_features_may_run() {
        let ours = feature_names();
        assert!(pinned(crate::facts::WASMTIME, &ours).is_ok());
        assert!(pinned("48.0.11", &ours).is_err());
        assert!(pinned(PINNED, &ours[1..]).is_err());
        assert!(pinned(PINNED, &[&ours[..], &["THREADS"]].concat()).is_err());
    }

    #[test]
    fn an_unknown_name_in_the_table_is_an_error() {
        let mut table = fuel_table();
        assert!(operator_cost(&table).is_ok());
        table.ops.insert("Fly".into(), 1.into());
        assert!(operator_cost(&table).is_err());
    }
}
