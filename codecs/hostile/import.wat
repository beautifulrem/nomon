;; Wants a clock from the host. Only the five functions of `nomon` exist: B_MODULE.
(module
  (import "nomon" "clock" (func $clock (result i64)))
  (memory (export "memory") 1)
  (func (export "nomon_run") (result i32) (i32.wrap_i64 (call $clock))))
