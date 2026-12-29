;; Lets its table grow by 1,000 entries, again and again: X_MEMORY above max_table_entries.
(module
  (memory (export "memory") 1)
  (table $table 1 funcref)
  (func (export "nomon_run") (result i32)
    (loop $again
      (drop (table.grow $table (ref.null func) (i32.const 1000)))
      (br $again))
    (i32.const 0)))
