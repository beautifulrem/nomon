;; A function with 1,000 locals and 5,000 blocks. Each block is a step at which the compiler
;; looks at every local, so the function weighs more than max_function_weight: B_COMPILE,
;; before the compiler has seen it.
(module
  (memory (export "memory") 1)
  (func (export "nomon_run") (result i32)
    (local i64) ;; times 1000
    (block) ;; times 5000
    (i32.const 0)))
