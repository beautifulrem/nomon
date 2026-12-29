// What the visitor's hand does to the stones. Loose stone behaves like heavy water
// when it is pressed or clicked; a moving hand only leaves a trail that closes behind it.
import { GRID, PIT } from "./render.js";

const CELL = 2, SIDE = GRID / CELL;
const STEP = 1 / 120, SPEED = 34, PULL = 26, DRAG = 2.6, HEAL = 0.965, EDGE = 18;
const QUIET = 0.01, TRAIL_MIN = 0.3;

export const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

export function createWater() {
  const height = new Float32Array(SIDE * SIDE), speed = new Float32Array(SIDE * SIDE), trail = new Float32Array(SIDE * SIDE);
  const surface = new Float32Array(GRID * GRID), relief = new Float32Array(GRID * GRID);
  // Waves die before the rim, so the field never shows where it ends.
  const calm = Float32Array.from(height, (_, i) => {
    const x = i % SIDE, z = (i / SIDE) | 0, rim = Math.min(x, z, SIDE - 1 - x, SIDE - 1 - z);
    return Math.exp(-STEP * 36 * Math.max(0, 1 - rim / EDGE) ** 2);
  });
  let left = 0;

  function around(x, z, radius, act) {
    const cx = x / CELL - 0.5, cz = z / CELL - 0.5, r = radius / CELL, reach = r * 2.2;
    for (let j = Math.max(1, Math.ceil(cz - reach)); j <= Math.min(SIDE - 2, cz + reach); j++)
      for (let i = Math.max(1, Math.ceil(cx - reach)); i <= Math.min(SIDE - 2, cx + reach); i++)
        act(j * SIDE + i, Math.exp(-((i - cx) ** 2 + (j - cz) ** 2) / (r * r)));
  }

  // Waves spread; the trail stays where it was drawn and heals.
  function settle() {
    for (let i = 0; i < surface.length; i++) {
      const fx = clamp(((i % GRID) + 0.5) / CELL - 0.5, 0, SIDE - 1.001), fz = clamp((((i / GRID) | 0) + 0.5) / CELL - 0.5, 0, SIDE - 1.001);
      const k = (fz | 0) * SIDE + (fx | 0), u = fx % 1, v = fz % 1;
      const at = (a) => (a[k] * (1 - u) + a[k + 1] * u) * (1 - v) + (a[k + SIDE] * (1 - u) + a[k + SIDE + 1] * u) * v;
      const h = at(height), line = at(trail);
      // Small waves tilt the light. Only deep presses need vertical stone faces.
      surface[i] = h;
      relief[i] = h * clamp((h * h - 1) / 15, 0, 1) + (line < TRAIL_MIN ? 0 : line < 0.75 ? 0.45 : 0.9);
    }
  }

  return {
    surface,
    relief,
    live: false,
    push(x, z, radius, amount) {
      // Balance the dip with a wider rim of displaced water.
      around(x, z, radius, (i, near) => (speed[i] += amount * near * (2 * near - 1)));
      this.live = true;
    },
    draw(x, z, radius, amount) {
      around(x, z, radius, (i, near) => (trail[i] = Math.max(trail[i], amount * near)));
      this.live = true;
    },
    // Hold the stones down at a depth; letting go is what makes the ring.
    press(x, z, radius, depth) {
      around(x, z, radius, (i, near) => {
        const floor = -depth * near;
        if (near > 0.1 && height[i] > floor) {
          height[i] += (floor - height[i]) * 0.35;
          speed[i] *= 0.5;
        }
      });
      this.live = true;
    },
    step(seconds) {
      if (!this.live) return;
      let most = Infinity;
      for (left = Math.min(left + seconds, 12 * STEP); left >= STEP; left -= STEP) {
        most = 0;
        for (let j = 1; j < SIDE - 1; j++)
          for (let i = j * SIDE + 1, end = i + SIDE - 2; i < end; i++) {
            const h = height[i];
            // Include diagonal neighbours so the rings stay round as they spread.
            const cross = height[i - 1] + height[i + 1] + height[i - SIDE] + height[i + SIDE];
            const corners = height[i - SIDE - 1] + height[i - SIDE + 1] + height[i + SIDE - 1] + height[i + SIDE + 1];
            const slope = (4 * cross + corners - 20 * h) / 6;
            speed[i] = (speed[i] + (SPEED * SPEED * slope - PULL * h - DRAG * speed[i]) * STEP) * calm[i];
          }
        for (let i = 0; i < height.length; i++) {
          trail[i] *= HEAL;
          height[i] = clamp((height[i] + speed[i] * STEP) * calm[i], -PIT, 16);
          most = Math.max(most, Math.abs(height[i]), Math.abs(speed[i]) * 0.1, trail[i] * (QUIET / TRAIL_MIN));
        }
      }
      if (most < QUIET) {
        height.fill(0);
        speed.fill(0);
        trail.fill(0);
        this.live = false;
      }
      settle();
    },
  };
}

// A value on a spring keeps its momentum when its target changes.
export const spring = (value, stiffness, damping) => ({
  value, speed: 0, target: value,
  step(seconds) {
    for (let t = Math.min(seconds, 0.05); t > 0; t -= STEP) {
      const dt = Math.min(t, STEP);
      this.speed += ((this.target - this.value) * stiffness - this.speed * damping) * dt;
      this.value += this.speed * dt;
    }
    return this.value;
  },
});

// Reads the pointer once per frame: where it is, how fast, and what it is doing.
export function createHand(signal) {
  const hand = { x: innerWidth / 2, y: innerHeight / 2, moved: false, down: false, released: false, turning: false, blank: true, dx: 0, dy: 0, still: 0, held: 0, free: true, touch: false };
  let startX = 0, startY = 0;
  const at = (e) => {
    hand.touch = e.pointerType === "touch";
    hand.free = !e.target.closest?.("a");
    if (hand.turning) { hand.dx += e.clientX - hand.x; hand.dy += e.clientY - hand.y; }
    hand.x = e.clientX;
    hand.y = e.clientY;
  };
  addEventListener("pointermove", (e) => {
    if (!e.isPrimary) return;
    if (e.clientX === hand.x && e.clientY === hand.y) return;
    if (hand.down && hand.blank && !hand.turning && Math.hypot(e.clientX - startX, e.clientY - startY) > 8) hand.turning = true;
    at(e);
    hand.moved = true;
    hand.still = 0;
  }, { signal });
  addEventListener("pointerdown", (e) => {
    if (e.button || !e.isPrimary) return;
    // A finger lands where the hand has never been, so it must not draw a line there.
    hand.jump = e.pointerType === "touch";
    at(e);
    startX = e.clientX;
    startY = e.clientY;
    hand.down = hand.free;
    hand.blank = !e.target.closest?.("h1, h2, p, cite");
    hand.held = 0;
    hand.moved = true;
  }, { signal });
  // A quick tap can start and end between two frames, so the release is kept for the next one.
  const end = (e) => {
    if (e.isPrimary === false) return;
    hand.released = hand.down && !hand.turning && e.type === "pointerup";
    hand.down = hand.turning = false;
    hand.jump = true;
  };
  addEventListener("pointerup", end, { signal });
  addEventListener("pointercancel", end, { signal });
  addEventListener("blur", end, { signal });
  addEventListener("selectstart", (e) => hand.down && hand.blank && e.preventDefault(), { signal });
  // A lifted finger also "leaves", but what it touched should stay touched.
  document.documentElement.addEventListener("pointerleave", (e) => {
    if (e.pointerType !== "touch") { hand.moved = false; hand.jump = true; }
  }, { signal });
  return hand;
}
