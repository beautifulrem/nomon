;; The start function never ends. It runs under the same fuel limit as the codec: X_FUEL.
(module
  (memory (export "memory") 1)
  (func $start (loop $again (br $again)))
  (start $start)
  (func (export "nomon_run") (result i32) (i32.const 0)))
