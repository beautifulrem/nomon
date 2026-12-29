;; Calls itself without end. The stack of the machine is full long before the fuel is used up,
;; and at a depth that depends on the processor: I_STACK.
(module
  (memory (export "memory") 1)
  (func $down (param $depth i32) (result i32)
    (i32.add (call $down (i32.add (local.get $depth) (i32.const 1))) (i32.const 1)))
  (func (export "nomon_run") (result i32) (call $down (i32.const 0))))
