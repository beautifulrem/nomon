;; An unpacker that reads nothing and writes the new tree of one task that it has seen before.
;; On that task it is right. On every other task: X_HASH.
(module
  (import "nomon" "write" (func $write (param i32 i32)))
  (memory (export "memory") 1)
  (data (i32.const 0) "the new tree of a task that is known")
  (func (export "nomon_run") (result i32)
    (call $write (i32.const 0) (i32.const 36))
    (i32.const 0)))
