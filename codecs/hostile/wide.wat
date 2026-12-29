;; A function of 1,000 calls, each of which moves 300 values to a function and 300 back.
;; A call weighs every value that it moves, so the function weighs more than
;; max_function_weight: B_COMPILE.
(module
  (memory (export "memory") 1)
  (func $wide
    (param i64) ;; times 300
    (result i64) ;; times 300
    (i64.const 0) ;; times 300
  )
  (func (export "nomon_run") (result i32)
    (i64.const 0) ;; times 300
    (call $wide) ;; times 1000
    (drop) ;; times 300
    (i32.const 0)))
