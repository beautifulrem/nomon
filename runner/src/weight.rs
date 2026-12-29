//! What a module may ask of the compiler. Compiling burns no fuel, so its cost is bounded here,
//! before it starts: by counts and by a weight. `docs/engine.md`, section 3, defines both.

use crate::engine;
use crate::facts::{
    MAX_FUNCTIONS, MAX_ITEMS, MAX_LOCALS, MAX_TABLE_ENTRIES, WEIGHT_BESIDE, WEIGHT_DEAR,
    WEIGHT_ENTRY, WEIGHT_LIBRARY,
};
use wasmtime::wasmparser::{
    BlockType, Element, ElementItems, ElementKind, FuncValidator, FunctionBody, Operator,
    OperatorsReader, Parser, Payload, ValidPayload, Validator, ValidatorResources,
    WasmModuleResources,
};
use wasmtime::{Result, bail, ensure};

/// The weight of the heaviest function, and of all functions together.
#[derive(Debug, Default)]
pub struct Weight {
    pub function: u64,
    pub module: u64,
}

/// Counts and weighs a module while it is validated. An error means that the module is not
/// valid, or that one of its counts is over the limit.
pub fn weigh(wasm: &[u8]) -> Result<Weight> {
    let mut validator = Validator::new_with_features(engine::features());
    let mut allocations = Default::default();
    let (mut seen, mut weight) = (Seen::default(), Weight::default());
    for payload in Parser::new(0).parse_all(wasm) {
        let payload = payload?;
        // Before the validator reserves room for what the section announces.
        count(&payload, &mut seen)?;
        if let ValidPayload::Func(function, body) = validator.payload(&payload)? {
            let mut function = function.into_validator(allocations);
            let one = weigh_function(&mut function, &body)?;
            weight.function = weight.function.max(one);
            weight.module += one;
            allocations = function.into_allocations();
        }
        if let Payload::TypeSection(types) = payload {
            // Every type gets an entry of its own, for calls that come from the host.
            for kind in types.into_iter_err_on_gc_types() {
                let kind = kind?;
                let values = (kind.params().len() + kind.results().len()) as u64;
                weight.module += (values + WEIGHT_BESIDE) * WEIGHT_ENTRY;
            }
        }
    }
    Ok(weight)
}

/// What `count` needs of the sections before the one it looks at.
#[derive(Default)]
struct Seen {
    functions: u64,
    table: u64,
}

impl Seen {
    /// An import is a function too: a module may import nothing else.
    fn functions(&mut self, more: u32) -> Result<()> {
        self.functions += u64::from(more);
        ensure!(self.functions <= MAX_FUNCTIONS, "{} functions", self.functions);
        Ok(())
    }
}

/// `rules.toml` limits these numbers.
fn count(payload: &Payload, seen: &mut Seen) -> Result<()> {
    let (items, name) = match payload {
        Payload::ImportSection(section) => return seen.functions(section.count()),
        Payload::FunctionSection(section) => return seen.functions(section.count()),
        Payload::TableSection(section) => {
            ensure!(section.count() <= 1, "{} tables", section.count());
            for table in section.clone() {
                seen.table = table?.ty.initial;
                ensure!(seen.table <= MAX_TABLE_ENTRIES, "{} table entries", seen.table);
            }
            return Ok(());
        }
        Payload::ElementSection(section) => {
            ensure!(
                u64::from(section.count()) <= MAX_ITEMS,
                "{} element segments",
                section.count()
            );
            for segment in section.clone() {
                placed(&segment?, seen.table)?;
            }
            return Ok(());
        }
        Payload::TypeSection(section) => (section.count(), "types"),
        Payload::GlobalSection(section) => (section.count(), "globals"),
        Payload::ExportSection(section) => (section.count(), "exports"),
        Payload::DataSection(section) => (section.count(), "data segments"),
        _ => return Ok(()),
    };
    ensure!(u64::from(items) <= MAX_ITEMS, "{items} {name}");
    Ok(())
}

/// The engine places a segment in the table before the module starts only if it is active, at
/// a fixed offset, a list of functions, and inside the table as it is declared. For any other
/// it compiles code that places every entry, and neither a count nor the weight sees that code.
/// A declared segment places nothing.
fn placed(segment: &Element, table: u64) -> Result<()> {
    let offset = match &segment.kind {
        ElementKind::Active { offset_expr, .. } => offset_expr.get_operators_reader().read()?,
        ElementKind::Declared => return Ok(()),
        ElementKind::Passive => bail!("a passive element segment"),
    };
    let (Operator::I32Const { value }, ElementItems::Functions(functions)) =
        (offset, &segment.items)
    else {
        bail!("an element segment that is no list of functions at a fixed offset");
    };
    let end = u64::from(value.cast_unsigned()) + u64::from(functions.count());
    ensure!(end <= table, "an element segment that ends at {end}, behind the table");
    Ok(())
}

/// `bytes + width * steps + dear operators + moved values`: a step is a place where the compiler
/// looks at every value that is alive, and the width is the most values that can be alive at
/// once, beside those that the compiler keeps like locals.
fn weigh_function(
    function: &mut FuncValidator<ValidatorResources>,
    body: &FunctionBody,
) -> Result<u64> {
    let mut reader = body.get_binary_reader();
    function.read_locals(&mut reader)?;
    let locals = u64::from(function.len_locals());
    ensure!(locals <= MAX_LOCALS, "{locals} locals in one function");

    let (mut steps, mut dear, mut stack) = (WEIGHT_ENTRY, 0, 0);
    let (mut handed, mut moved) = (0, 0);
    let mut operators = OperatorsReader::new(reader);
    while !operators.eof() {
        let (operator, offset) = operators.read_with_offset()?;
        function.op(offset, &operator)?;
        steps += steps_of(&operator);
        dear += u64::from(is_dear(&operator));
        stack = stack.max(function.operand_stack_height());
        let (on, across) = values_of(function.resources(), &operator);
        handed += on;
        moved += across;
    }
    operators.finish()?;
    let width = locals + handed + u64::from(stack) + WEIGHT_BESIDE;
    Ok(body.range().len() as u64 + width * steps + WEIGHT_DEAR * dear + WEIGHT_ENTRY * moved)
}

/// The values that an operator names by a type, and not by its operands. First those that a
/// block hands on: the results of a `block` or an `if`, and for a `loop` its parameters as well.
/// The engine makes a variable of each, as of a local, and keeps a place for it in every block
/// of the function. Then those that a call moves to the function and back.
fn values_of(types: &ValidatorResources, operator: &Operator) -> (u64, u64) {
    let of_type = |index| {
        let kind = types.sub_type_at(index).expect("the validator took the operator");
        let kind = kind.unwrap_func();
        (kind.params().len() as u64, kind.results().len() as u64)
    };
    let of_block = |kind: &BlockType| match kind {
        BlockType::Empty => (0, 0),
        BlockType::Type(_) => (0, 1),
        BlockType::FuncType(index) => of_type(*index),
    };
    match operator {
        Operator::Block { blockty } | Operator::If { blockty } => (of_block(blockty).1, 0),
        Operator::Loop { blockty } => (of_block(blockty).0 + of_block(blockty).1, 0),
        Operator::Call { function_index } => {
            let index = types.type_index_of_function(*function_index);
            let (parameters, results) = of_type(index.expect("the validator took the operator"));
            (0, parameters + results)
        }
        Operator::CallIndirect { type_index, .. } => {
            (0, of_type(*type_index).0 + of_type(*type_index).1)
        }
        _ => (0, 0),
    }
}

fn steps_of(operator: &Operator) -> u64 {
    use Operator::*;
    match operator {
        BrTable { targets } => u64::from(targets.len()) + 1,
        Block { .. } | Loop { .. } | If { .. } | Else => 1,
        Br { .. } | BrIf { .. } | Return | Call { .. } => 1,
        CallIndirect { .. } | RefFunc { .. } => WEIGHT_LIBRARY,
        MemorySize { .. } | MemoryGrow { .. } | MemoryCopy { .. } | MemoryFill { .. } => {
            WEIGHT_LIBRARY
        }
        MemoryInit { .. } | DataDrop { .. } | ElemDrop { .. } => WEIGHT_LIBRARY,
        TableGet { .. } | TableSet { .. } | TableSize { .. } | TableGrow { .. } => WEIGHT_LIBRARY,
        TableFill { .. } | TableCopy { .. } | TableInit { .. } => WEIGHT_LIBRARY,
        _ => 0,
    }
}

/// The operators that become many instructions on one of the two processors, found by measuring
/// every operator alone and in pairs (`research/runner/operators.py`): a float whose NaN the engine
/// makes the canonical one, a float that becomes an integer, a long that becomes a float, a count of
/// bits.
fn is_dear(operator: &Operator) -> bool {
    use Operator::*;
    matches!(
        operator,
        I32Popcnt
            | I64Popcnt
            | I8x16Popcnt
            | I32TruncF32S
            | I32TruncF32U
            | I32TruncF64S
            | I32TruncF64U
            | I64TruncF32S
            | I64TruncF32U
            | I64TruncF64S
            | I64TruncF64U
            | I32TruncSatF32S
            | I32TruncSatF32U
            | I32TruncSatF64S
            | I32TruncSatF64U
            | I64TruncSatF32S
            | I64TruncSatF32U
            | I64TruncSatF64S
            | I64TruncSatF64U
            | I32x4TruncSatF32x4U
            | I32x4TruncSatF64x2UZero
            | F32ConvertI64U
            | F64ConvertI64U
            | I32x4ExtAddPairwiseI16x8U
            | F32Add
            | F32Sub
            | F32Mul
            | F32Div
            | F32Min
            | F32Max
            | F32Sqrt
            | F32Ceil
            | F32Floor
            | F32Trunc
            | F32Nearest
            | F32DemoteF64
            | F64Add
            | F64Sub
            | F64Mul
            | F64Div
            | F64Min
            | F64Max
            | F64Sqrt
            | F64Ceil
            | F64Floor
            | F64Trunc
            | F64Nearest
            | F64PromoteF32
            | F32x4Add
            | F32x4Sub
            | F32x4Mul
            | F32x4Div
            | F32x4Min
            | F32x4Max
            | F32x4Sqrt
            | F32x4Ceil
            | F32x4Floor
            | F32x4Trunc
            | F32x4Nearest
            | F32x4DemoteF64x2Zero
            | F64x2Add
            | F64x2Sub
            | F64x2Mul
            | F64x2Div
            | F64x2Min
            | F64x2Max
            | F64x2Sqrt
            | F64x2Ceil
            | F64x2Floor
            | F64x2Trunc
            | F64x2Nearest
            | F64x2PromoteLowF32x4
    )
}
