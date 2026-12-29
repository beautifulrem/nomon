;; The other side of long_pack.wat. At the end it reads the first changed page back from its own
;; output and compares it with the patch, so every one of the five calls has passed 4 GiB.
(module
  (import "nomon" "input_len" (func $len (param i32) (result i64)))
  (import "nomon" "read" (func $read (param i32 i64 i32 i32) (result i32)))
  (import "nomon" "write" (func $write (param i32 i32)))
  (import "nomon" "output_len" (func $done (result i64)))
  (import "nomon" "read_output" (func $read_output (param i64 i32 i32) (result i32)))
  (memory (export "memory") 3)
  (func $next (param $at i64) (result i64) ;; the offset of the page that the patch has at $at
    (if (i32.eqz (call $read (i32.const 1) (local.get $at) (i32.const 131072) (i32.const 8)))
      (then (return (i64.const -1))))
    (i64.load (i32.const 131072)))
  (func (export "nomon_run") (result i32)
    (local $offset i64) (local $count i32) (local $patch i64) (local $changed i64) (local $at i32)
    (local.set $changed (call $next (i64.const 0)))
    (loop $page
      (local.set $count (call $read (i32.const 0) (local.get $offset) (i32.const 0) (i32.const 65536)))
      (if (i64.eq (local.get $offset) (local.get $changed)) (then
        (drop (call $read (i32.const 1) (i64.add (local.get $patch) (i64.const 8)) (i32.const 0) (local.get $count)))
        (local.set $patch (i64.add (local.get $patch) (i64.extend_i32_u (i32.add (local.get $count) (i32.const 8)))))
        (local.set $changed (call $next (local.get $patch)))))
      (call $write (i32.const 0) (local.get $count))
      (local.set $offset (i64.add (local.get $offset) (i64.extend_i32_u (local.get $count))))
      (br_if $page (local.get $count)))
    (if (i64.ne (call $done) (call $len (i32.const 0))) (then (return (i32.const 1))))
    (drop (call $read (i32.const 1) (i64.const 8) (i32.const 0) (i32.const 65536)))
    (if (i32.ne (i32.const 65536)
          (call $read_output (call $next (i64.const 0)) (i32.const 65536) (i32.const 65536)))
      (then (return (i32.const 2))))
    (loop $word
      (if (i64.ne (i64.load (local.get $at)) (i64.load offset=65536 (local.get $at)))
        (then (return (i32.const 3))))
      (local.set $at (i32.add (local.get $at) (i32.const 8)))
      (br_if $word (i32.lt_u (local.get $at) (i32.const 65536))))
    (i32.const 0)))
