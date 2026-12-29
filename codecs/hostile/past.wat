;; Reads at the end of an input, far behind it, across it and with no length. Each of these has
;; one defined answer, so the output is the same on every host: ok.
(module
  (import "nomon" "input_len" (func $input_len (param i32) (result i64)))
  (import "nomon" "read" (func $read (param i32 i64 i32 i32) (result i32)))
  (import "nomon" "write" (func $write (param i32 i32)))
  (memory (export "memory") 1)
  ;; Appends the number of bytes that a read gave, and the 8 bytes that it could have changed.
  (func $note (param $count i32)
    (i32.store (i32.const 0) (local.get $count))
    (call $write (i32.const 0) (i32.const 4))
    (call $write (i32.const 16) (i32.const 8))
    (i64.store (i32.const 16) (i64.const 0)))
  (func (export "nomon_run") (result i32)
    (local $size i64)
    (local.set $size (call $input_len (i32.const 1)))
    (call $note (call $read (i32.const 1) (local.get $size) (i32.const 16) (i32.const 8)))
    (call $note
      (call $read (i32.const 1) (i64.const 0x7fffffffffffffff) (i32.const 16) (i32.const 8)))
    (call $note
      (call $read
        (i32.const 1) (i64.sub (local.get $size) (i64.const 2)) (i32.const 16) (i32.const 8)))
    (call $note (call $read (i32.const 1) (i64.const 0) (i32.const 16) (i32.const 0)))
    (i32.const 0)))
