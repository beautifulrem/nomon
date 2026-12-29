;; Declares 4 GiB of memory from the start. It is refused before the first instruction: X_MEMORY.
(module
  (memory (export "memory") 65536)
  (func (export "nomon_run") (result i32) (i32.const 0)))
