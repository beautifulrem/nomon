;; Never ends by itself. The fuel limit ends it: X_FUEL. With fuel for a year, the clock does.
(module
  (memory (export "memory") 1)
  (func (export "nomon_run") (result i32)
    (loop $again (br $again))
    (i32.const 0)))
