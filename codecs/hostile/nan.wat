;; Makes NaN results in ways whose bits differ between processors, and writes them out. With
;; NaN canonicalisation every result of arithmetic is the same quiet NaN, so the output is the
;; same everywhere: ok. Operators that only move bits keep them on every processor.
(module
  (import "nomon" "write" (func $write (param i32 i32)))
  (memory (export "memory") 1)
  (global $at (mut i32) (i32.const 0))
  (func $f64 (param $value f64)
    (f64.store (global.get $at) (local.get $value))
    (global.set $at (i32.add (global.get $at) (i32.const 8))))
  (func $f32 (param $value f32)
    (f32.store (global.get $at) (local.get $value))
    (global.set $at (i32.add (global.get $at) (i32.const 4))))
  (func $v128 (param $value v128)
    (v128.store (global.get $at) (local.get $value))
    (global.set $at (i32.add (global.get $at) (i32.const 16))))

  ;; The operands arrive as parameters, so nothing can be worked out before the run.
  (func $doubles (param $zero f64) (param $inf f64) (param $nan f64) (param $other f64)
    (call $f64 (f64.div (local.get $zero) (local.get $zero)))
    (call $f64 (f64.sub (local.get $inf) (local.get $inf)))
    (call $f64 (f64.mul (local.get $inf) (local.get $zero)))
    (call $f64 (f64.sqrt (f64.neg (local.get $inf))))
    (call $f64 (f64.add (local.get $nan) (local.get $other)))
    (call $f64 (f64.add (local.get $other) (local.get $nan)))
    (call $f64 (f64.min (local.get $nan) (local.get $zero)))
    (call $f64 (f64.max (local.get $zero) (local.get $other)))
    (call $f64 (f64.ceil (local.get $nan)))
    (call $f64 (f64.floor (local.get $other)))
    (call $f64 (f64.trunc (local.get $nan)))
    (call $f64 (f64.nearest (local.get $other)))
    (call $f64 (f64.promote_f32 (f32.demote_f64 (local.get $nan))))
    (call $f32 (f32.demote_f64 (local.get $other)))
    (call $f32 (f32.div (f32.demote_f64 (local.get $zero)) (f32.demote_f64 (local.get $zero))))
    ;; Bits that are only moved.
    (call $f64 (f64.neg (local.get $nan)))
    (call $f64 (f64.abs (local.get $other)))
    (call $f64 (f64.copysign (local.get $nan) (local.get $other))))

  (func $vectors (param $zero v128) (param $nan v128)
    (call $v128 (f32x4.div (local.get $zero) (local.get $zero)))
    (call $v128 (f64x2.div (local.get $zero) (local.get $zero)))
    (call $v128 (f32x4.add (local.get $nan) (local.get $nan)))
    (call $v128 (f64x2.mul (local.get $nan) (local.get $zero)))
    (call $v128 (f32x4.min (local.get $nan) (local.get $zero)))
    (call $v128 (f64x2.max (local.get $zero) (local.get $nan)))
    (call $v128 (f32x4.sqrt (local.get $nan)))
    (call $v128 (f64x2.ceil (local.get $nan)))
    (call $v128 (f32x4.nearest (local.get $nan)))
    (call $v128 (f32x4.demote_f64x2_zero (local.get $nan)))
    (call $v128 (f64x2.promote_low_f32x4 (local.get $nan)))
    ;; Bits that are only moved.
    (call $v128 (f32x4.neg (local.get $nan)))
    (call $v128 (f64x2.pmin (local.get $nan) (local.get $zero))))

  (func (export "nomon_run") (result i32)
    (call $doubles
      (f64.const 0) (f64.const inf) (f64.const nan:0x1) (f64.const -nan:0x8000000000002))
    (call $vectors
      (v128.const i64x2 0 0)
      (v128.const i32x4 0x7f800001 0xffc00002 0x7ff00000 0xfff80003))
    (call $write (i32.const 0) (global.get $at))
    (i32.const 0)))
