;; Asks the host to write two bytes, of which the second lies behind its memory: X_BAD_CALL.
(module
  (import "nomon" "write" (func $write (param i32 i32)))
  (memory (export "memory") 1)
  (func (export "nomon_run") (result i32)
    (call $write (i32.const 65535) (i32.const 2))
    (i32.const 0)))
