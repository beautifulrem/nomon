;; Writes one page of output, again and again: X_OUTPUT at the limit of the job.
(module
  (import "nomon" "write" (func $write (param i32 i32)))
  (memory (export "memory") 1)
  (func (export "nomon_run") (result i32)
    (loop $again
      (call $write (i32.const 0) (i32.const 65536))
      (br $again))
    (i32.const 0)))
