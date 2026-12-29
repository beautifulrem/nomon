;; Takes 16 MiB more memory, again and again. Above the limit of the job the run ends, and the
;; module never sees a refusal that it could react to: X_MEMORY.
(module
  (memory (export "memory") 1)
  (func (export "nomon_run") (result i32)
    (loop $again
      (drop (memory.grow (i32.const 256)))
      (br $again))
    (i32.const 0)))
