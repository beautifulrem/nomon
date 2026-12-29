;; Packs two files of one size that may be larger than any memory of a module. The patch is, for each
;; page that differs, its offset in eight bytes and then the new page. Two pages of memory hold it all.
(module
  (import "nomon" "input_len" (func $len (param i32) (result i64)))
  (import "nomon" "read" (func $read (param i32 i64 i32 i32) (result i32)))
  (import "nomon" "write" (func $write (param i32 i32)))
  (memory (export "memory") 3)
  (func (export "nomon_run") (result i32)
    (local $offset i64) (local $count i32) (local $at i32)
    (if (i64.ne (call $len (i32.const 0)) (call $len (i32.const 1))) (then (return (i32.const 1))))
    (loop $page
      (drop (call $read (i32.const 0) (local.get $offset) (i32.const 0) (i32.const 65536)))
      (local.set $count (call $read (i32.const 1) (local.get $offset) (i32.const 65536) (i32.const 65536)))
      (local.set $at (i32.const 0))
      (block $same
        (block $differs
          (loop $word
            (br_if $same (i32.ge_u (local.get $at) (local.get $count)))
            (br_if $differs (i64.ne (i64.load (local.get $at)) (i64.load offset=65536 (local.get $at))))
            (local.set $at (i32.add (local.get $at) (i32.const 8)))
            (br $word)))
        (i64.store (i32.const 131072) (local.get $offset))
        (call $write (i32.const 131072) (i32.const 8))
        (call $write (i32.const 65536) (local.get $count)))
      (local.set $offset (i64.add (local.get $offset) (i64.extend_i32_u (local.get $count))))
      (br_if $page (local.get $count)))
    (i32.const 0)))
