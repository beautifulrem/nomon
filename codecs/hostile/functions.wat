;; 100,000 empty functions, more than max_functions: B_MODULE. A line that ends in "times" and
;; a number stands for that many copies of itself; the test writes them out.
(module
  (memory (export "memory") 1)
  (func (export "nomon_run") (result i32) (i32.const 0))
  (func) ;; times 100000
)
