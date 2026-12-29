;; A function with 50,000 locals, more than max_locals: B_MODULE.
(module
  (memory (export "memory") 1)
  (func (export "nomon_run") (result i32)
    (local i64) ;; times 50000
    (i32.const 0)))
