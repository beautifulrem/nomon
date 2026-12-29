;; Asks the host for one byte, again and again. Every call costs fuel, so the host does not
;; work for free: X_FUEL.
(module
  (import "nomon" "read" (func $read (param i32 i64 i32 i32) (result i32)))
  (memory (export "memory") 1)
  (func (export "nomon_run") (result i32)
    (loop $again
      (drop (call $read (i32.const 0) (i64.const 0) (i32.const 0) (i32.const 1)))
      (br $again))
    (i32.const 0)))
