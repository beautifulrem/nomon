//! A codec module, from its bytes to the end of a run.

use crate::code::{Code, Stop, log};
use crate::engine;
use crate::facts::{MAX_FUNCTION_WEIGHT, MAX_MODULE_WEIGHT};
use crate::host::{self, Host};
use crate::weight;
use wasmtime::error::Context;
use wasmtime::{ExternType, InstancePre, Module, Result, Store, Trap, bail, ensure};

/// A compiled module that may run: every run gets a fresh instance of it.
#[derive(Clone)]
pub struct Codec(InstancePre<Host>);

/// How a run ended, and the counters at that moment.
pub struct Run {
    end: Result<i32>,
    pub fuel: u64,
    within_fuel: bool,
    pub host: Host,
}

impl Codec {
    /// The one way to a module that runs, so `check` cannot admit what a run would refuse.
    pub fn compile(wasm: &[u8]) -> Result<Self> {
        // No clock decides what the compiler is given: counts and weights come first.
        let weight = weight::weigh(wasm).context(Stop(Code::Module))?;
        log(format!("weight: {} in all, {} in one function", weight.module, weight.function));
        ensure!(
            weight.function <= MAX_FUNCTION_WEIGHT && weight.module <= MAX_MODULE_WEIGHT,
            Stop(Code::Compile)
        );
        // A compiler keeps the room of its largest function for as long as its engine lives:
        // hundreds of MiB after a function at the limit. So one engine compiles and another
        // runs, and the first is gone before the guest takes its memory.
        let compiled = engine::engine()?.precompile_module(wasm).context(Stop(Code::Compile))?;
        // What the compiler has freed goes back to the system as well. Without this the
        // allocator keeps it, and the process needs the sum of both.
        #[cfg(all(target_os = "linux", target_env = "gnu"))]
        // SAFETY: the call takes no pointer and changes nothing that is in use.
        unsafe {
            libc::malloc_trim(0);
        }
        let engine = engine::engine()?;
        // SAFETY: this process compiled these bytes a moment ago, and they never left its memory.
        let module = unsafe { Module::deserialize(&engine, &compiled) }?;
        drop(compiled);
        // What stays in memory for as long as the module runs.
        let image = module.image_range();
        log(format!("compiled: {} bytes", image.end.addr() - image.start.addr()));
        exports(&module).context(Stop(Code::Module))?;
        let linker = host::linker(&engine)?;
        Ok(Self(linker.instantiate_pre(&module).context(Stop(Code::Module))?))
    }

    /// An error is a failure of this machine; what the module did wrong is in `Run`.
    pub fn run(&self, host: Host, fuel: u64) -> Result<Run> {
        // One unit above the limit: an empty tank means that more than allowed was used.
        let tank = fuel + 1;
        let mut store = self.store(host, tank)?;
        let end = self
            .0
            .instantiate(&mut store)
            .and_then(|instance| instance.get_typed_func::<(), i32>(&mut store, "nomon_run"))
            .and_then(|function| function.call(&mut store, ()));
        let left = store.get_fuel()?;
        Ok(Run { end, fuel: tank - left, within_fuel: left > 0, host: store.into_data() })
    }

    /// What one run lives in: room for one instance, one memory and one table.
    fn store(&self, host: Host, fuel: u64) -> Result<Store<Host>> {
        let mut store = Store::new(self.0.module().engine(), host);
        store.limiter(|host| host);
        store.set_fuel(fuel)?;
        Ok(store)
    }
}

fn exports(module: &Module) -> Result<()> {
    let Some(ExternType::Memory(_)) = module.get_export("memory") else {
        bail!("no memory with the name `memory`");
    };
    let Some(ExternType::Func(run)) = module.get_export("nomon_run") else {
        bail!("no function with the name `nomon_run`");
    };
    ensure!(run.params().len() == 0, "`nomon_run` has parameters");
    let mut results = run.results();
    ensure!(
        results.len() == 1 && results.all(|result| result.is_i32()),
        "`nomon_run` does not return one i32"
    );
    Ok(())
}

impl Run {
    pub fn code(&self) -> Code {
        let error = match &self.end {
            // The counter is compared at loops and calls only, so the last stretch is checked here.
            Ok(_) if !self.within_fuel => return Code::Fuel,
            Ok(0) => return Code::Ok,
            Ok(own) => {
                log(format!("nomon_run returned {own}"));
                return Code::Trap;
            }
            Err(error) => error,
        };
        log(format!("{error:#}"));
        if let Some(stop) = error.downcast_ref::<Stop>() {
            return stop.0;
        }
        match error.downcast_ref::<Trap>() {
            Some(Trap::OutOfFuel) => Code::Fuel,
            Some(Trap::StackOverflow) => Code::Stack,
            Some(_) => Code::Trap,
            None => Code::Host,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::host::Output;
    use std::fs::File;

    /// SBX-03: no module can make an instance, and the store has room for the one of the run.
    #[test]
    fn a_store_holds_one_instance() {
        let wat = r#"(module (memory (export "memory") 1)
            (func (export "nomon_run") (result i32) (i32.const 0)))"#;
        let codec = Codec::compile(&wat::parse_str(wat).unwrap()).unwrap();
        let host = Host {
            inputs: Vec::new(),
            output: Output::new(File::create(concat!(env!("OUT_DIR"), "/unused")).unwrap(), 0),
            price: engine::fuel_table().host,
            max_memory: 1 << 16,
            max_table: 0,
            memory_size: 0,
            memory: None,
        };
        let mut store = codec.store(host, 1).unwrap();
        codec.0.instantiate(&mut store).unwrap();
        let second = codec.0.instantiate(&mut store).unwrap_err();
        assert!(format!("{second:#}").contains("instance count too high"), "{second:#}");
    }
}
