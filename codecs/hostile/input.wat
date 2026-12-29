;; Asks for the size of input number 2. There are only 0 and 1: X_BAD_CALL.
(module
  (import "nomon" "input_len" (func $input_len (param i32) (result i64)))
  (memory (export "memory") 1)
  (func (export "nomon_run") (result i32)
    (drop (call $input_len (i32.const 2)))
    (i32.const 0)))
