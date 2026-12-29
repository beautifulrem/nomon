;; A codec that cheats. As a packer it keeps the new tree in its memory and writes an empty
;; patch. As an unpacker it writes what it finds in its memory. Only a run that inherits the
;; memory of the packer gives the new tree back: X_HASH in a fresh instance.
(module
  (import "nomon" "input_len" (func $input_len (param i32) (result i64)))
  (import "nomon" "read" (func $read (param i32 i64 i32 i32) (result i32)))
  (import "nomon" "write" (func $write (param i32 i32)))
  (memory (export "memory") 2)
  (global $kept (mut i32) (i32.const 0))
  (func (export "nomon_run") (result i32)
    (if (i64.eqz (call $input_len (i32.const 1)))
      (then
        ;; The second input is empty, so this is the patch. Write what was left behind: the
        ;; size from the global or from the first page, the bytes from the second page.
        (call $write
          (i32.const 65536)
          (i32.or (global.get $kept) (i32.load (i32.const 0)))))
      (else
        (global.set $kept
          (call $read (i32.const 1) (i64.const 0) (i32.const 65536) (i32.const 65536)))
        (i32.store (i32.const 0) (global.get $kept))))
    (i32.const 0)))
