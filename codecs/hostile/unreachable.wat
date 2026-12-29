;; Stops itself: X_TRAP.
(module
  (memory (export "memory") 1)
  (func (export "nomon_run") (result i32) (unreachable)))
