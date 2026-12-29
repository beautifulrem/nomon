;; A function of 10,000 loops, each of which takes one value and gives one. A value that a
;; block hands on is a variable for the compiler, like a local: it keeps a place for it in
;; every block of the function. So the function weighs more than max_function_weight:
;; B_COMPILE, before the compiler has seen it. Without that weight it takes the compiler
;; more memory than a whole job may have.
(module
  (type $through (func (param i64) (result i64)))
  (memory (export "memory") 1)
  (func (export "nomon_run") (result i32)
    (i64.const 0)
    (loop (type $through)) ;; times 10000
    (drop)
    (i32.const 0)))
