;; An unpacker that gives back its patch with one bit of the first byte turned. With `copy` as the packer the
;; patch is the new tree, so the result is wrong in one bit only: X_HASH.
(module
  (import "nomon" "read" (func $read (param i32 i64 i32 i32) (result i32)))
  (import "nomon" "write" (func $write (param i32 i32)))
  (memory (export "memory") 1)
  (func (export "nomon_run") (result i32)
    (local $offset i64) (local $count i32)
    (loop $next
      (local.set $count
        (call $read (i32.const 1) (local.get $offset) (i32.const 0) (i32.const 65536)))
      (if (i64.eqz (local.get $offset))
        (then (i32.store8 (i32.const 0) (i32.xor (i32.load8_u (i32.const 0)) (i32.const 1)))))
      (call $write (i32.const 0) (local.get $count))
      (local.set $offset (i64.add (local.get $offset) (i64.extend_i32_u (local.get $count))))
      (br_if $next (local.get $count)))
    (i32.const 0)))
