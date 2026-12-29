// What the visitor's hand does to the stones. Loose stone behaves like heavy water
// when it is pressed or clicked; a moving hand only leaves a trail that closes behind it.
import { GRID, PIT } from "./render.js";

const CELL = 2, SIDE = GRID / CELL;
const STEP = 1 / 120, SPEED = 44, PULL = 26, DRAG = 2.1, HEAL = 0.965, EDGE = 9, TERRACE = 1.1;

export const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

// The first terrace is half a step: under a low sun even that throws a clear shadow.
const terrace = (h) => {
  const steps = Math.abs(h) / TERRACE;
  return steps < 0.3 ? 0 : Math.sign(h) * TERRACE * (steps < 0.9 ? 0.45 : Math.round(steps));
};

export function createWater() {
  const height = new Float32Array(SIDE * SIDE), speed = new Float32Array(SIDE * SIDE), trail = new Float32Array(SIDE * SIDE);
  const surface = new Float32Array(GRID * GRID);
  // Waves die before the rim, so the field never shows where it ends.
  const calm = Float32Array.from(height, (_, i) => {
    const x = i % SIDE, z = (i / SIDE) | 0, rim = Math.min(x, z, SIDE - 1 - x, SIDE - 1 - z);
    return rim < 1 ? 0 : Math.exp(-STEP * (DRAG + 14 * Math.max(0, 1 - rim / EDGE)));
  });
  let left = 0;

  function around(x, z, radius, act) {
    const cx = x / CELL - 0.5, cz = z / CELL - 0.5, r = radius / CELL, reach = r * 2.2;
    for (let j = Math.max(1, Math.ceil(cz - reach)); j <= Math.min(SIDE - 2, cz + reach); j++)
      for (let i = Math.max(1, Math.ceil(cx - reach)); i <= Math.min(SIDE - 2, cx + reach); i++)
        act(j * SIDE + i, Math.exp(-((i - cx) ** 2 + (j - cz) ** 2) / (r * r)));
  }

  // The height of every stone: waves in terraces, and over them the trail of the hand.
  // Waves spread; the trail stays where it was drawn and heals.
  function settle() {
    for (let i = 0; i < surface.length; i++) {
      const fx = clamp(((i % GRID) + 0.5) / CELL - 0.5, 0, SIDE - 1.001), fz = clamp((((i / GRID) | 0) + 0.5) / CELL - 0.5, 0, SIDE - 1.001);
      const k = (fz | 0) * SIDE + (fx | 0), u = fx % 1, v = fz % 1;
      const at = (a) => (a[k] * (1 - u) + a[k + 1] * u) * (1 - v) + (a[k + SIDE] * (1 - u) + a[k + SIDE + 1] * u) * v;
      const line = at(trail);
      surface[i] = terrace(at(height)) + (line < 0.3 ? 0 : line < 0.75 ? 0.45 : 0.9);
    }
  }

  return {
    surface,
    live: false,
    push(x, z, radius, amount) {
      around(x, z, radius, (i, near) => (speed[i] += amount * near));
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
      for (left = Math.min(left + seconds, 5 * STEP); left >= STEP; left -= STEP) {
        most = 0;
        for (let j = 1; j < SIDE - 1; j++)
          for (let i = j * SIDE + 1, end = i + SIDE - 2; i < end; i++) {
            const h = height[i];
            const slope = height[i - 1] + height[i + 1] + height[i - SIDE] + height[i + SIDE] - 4 * h;
            speed[i] = (speed[i] + (SPEED * SPEED * slope - PULL * h) * STEP) * calm[i];
          }
        for (let i = 0; i < height.length; i++) {
          trail[i] *= HEAL;
          height[i] = clamp(height[i] + speed[i] * STEP, -PIT, 16);
          most = Math.max(most, Math.abs(height[i]), Math.abs(speed[i]) * 0.1, trail[i]);
        }
      }
      if (most < 0.3) {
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
export function createHand() {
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
    if (e.clientX === hand.x && e.clientY === hand.y) return;
    if (hand.down && hand.blank && !hand.turning && Math.hypot(e.clientX - startX, e.clientY - startY) > 8) hand.turning = true;
    at(e);
    hand.moved = true;
    hand.still = 0;
  });
  addEventListener("pointerdown", (e) => {
    if (e.button) return;
    // A finger lands where the hand has never been, so it must not draw a line there.
    hand.jump = e.pointerType === "touch";
    at(e);
    startX = e.clientX;
    startY = e.clientY;
    hand.down = hand.free;
    hand.blank = !e.target.closest?.("h1, h2, p, cite");
    hand.held = 0;
    hand.moved = true;
  });
  // A quick tap can start and end between two frames, so the release is kept for the next one.
  const end = (e) => {
    hand.released = hand.down && !hand.turning && e.type === "pointerup";
    hand.down = hand.turning = false;
  };
  addEventListener("pointerup", end);
  addEventListener("pointercancel", end);
  addEventListener("selectstart", (e) => hand.down && hand.blank && e.preventDefault());
  // A lifted finger also "leaves", but what it touched should stay touched.
  document.documentElement.addEventListener("pointerleave", (e) => {
    if (e.pointerType !== "touch") { hand.moved = false; hand.jump = true; }
  });
  return hand;
}
