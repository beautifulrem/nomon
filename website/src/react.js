// Turns what the hand does into what the stones, the sun and the lamp do.
// One rule per gesture; day.js says when each gesture means something else.
import { clamp, createHand, createWater, spring } from "./hand.js";
import { PIT } from "./render.js";
import { PLATE, plates } from "./scenes.js";

export const mix = (a, b, t) => a + (b - a) * t;
const REST = 0.5; // seconds of stillness before the pointer stands up
const FLICK = 420; // stones per second that count as a full-speed stroke

export function createReactions(signal) {
  const hand = createHand(signal), water = createWater();
  const sun = { turn: spring(0, 70, 9), lift: spring(0, 70, 11), x: spring(0, 40, 11), z: spring(0, 40, 11) };
  const needle = { x: 0, z: 0, half: 1, height: 0, spring: spring(0, 150, 15) };
  const ring = Array.from({ length: 12 }, (_, i) => ({ angle: (i * Math.PI) / 6, major: i % 3 === 0, spring: spring(0, 170, 17) }));
  const lamp = { x: spring(128, 90, 15), z: spring(128, 90, 15), glow: spring(0, 26, 10) };
  const lifts = [0, 1, 2].map(() => spring(0, 120, 13));
  const wrong = [];
  let last = null, pace = 0;

  // Points are laid down by distance, so a flick stays one line at any frame rate.
  function stroke(from, to, seconds) {
    const length = Math.hypot(to[0] - from[0], to[1] - from[1]);
    if (length < 0.05) return (pace *= Math.exp(-seconds * 8));
    pace = mix(pace, Math.min(1, length / seconds / FLICK), 0.4);
    // One shape for every speed: a round swell that thins into a comet as the hand hurries.
    const radius = mix(6.5, 2.4, Math.min(1, pace * 1.6)), rise = mix(1, 1.5, pace) * Math.min(1, length / seconds / 15);
    for (let i = 0, count = Math.ceil(length / 1.5); i++ < count; )
      water.draw(mix(from[0], to[0], i / count), mix(from[1], to[1], i / count), radius, rise);
    return pace;
  }

  function release(point, now) {
    const { held } = hand;
    hand.still = -1; // Let the ripple pass before the sundial rises again.
    water.push(point[0], point[1], 6, -mix(150, 30, Math.min(1, held * 2)));
    // At noon a click is a wrong byte: it stands, the light finds it, it goes.
    if (held < 0.35 && now.growth === 1 && now.elevation > 88 && now.hour < 14.5)
      wrong.push({ x: Math.floor(point[0]) + 0.5, z: Math.floor(point[1]) + 0.5, half: 1, height: 0, age: 0, spring: spring(0, 180, 14) });
  }

  function standing(seconds, point, now, sunHeight) {
    const size = now.span / 272, only = now.elevation < 80 && now.walls + now.updates < 0.05; // not over data, noon or night
    const rest = point && hand.free && !hand.touch && !hand.down && hand.still > REST && only;
    if (rest && needle.spring.value < 0.4) { needle.x = Math.floor(point[0]) + 0.5; needle.z = Math.floor(point[1]) + 0.5; }
    const near = point && Math.hypot(point[0] - needle.x, point[1] - needle.z) < 3;
    // Tall under a high sun, short under a low one: the tip of its shadow stays near the ring.
    needle.spring.target = rest && near ? size * clamp(30 * Math.tan((sunHeight * Math.PI) / 180), 9, 20) : 0;
    needle.height = needle.spring.step(seconds);
    const posts = needle.height > 0.05 ? [needle] : [];
    ring.forEach((tick, i) => {
      tick.spring.target = needle.spring.target && hand.still > REST + 0.15 + i * 0.045 ? 1.2 * size : 0;
      tick.height = tick.spring.step(seconds);
      tick.half = tick.major ? 2 : 1;
      tick.x = needle.x + Math.round(Math.sin(tick.angle) * 27 * size);
      tick.z = needle.z - Math.round(Math.cos(tick.angle) * 27 * size);
      if (tick.height > 0.05) posts.push(tick);
    });
    return posts;
  }

  // Hold the stones down; the longer, the deeper and wider.
  function press(seconds, point, now) {
    if (hand.down) hand.held += seconds;
    if (hand.down && point && !hand.turning) {
      const deep = Math.min(1, hand.held / 1.2);
      water.press(point[0], point[1], mix(5, 13, deep), mix(4, PIT, deep));
    }
    if (hand.released && point) release(point, now);
    hand.released = false;
  }

  // Dragging turns the sun by hand; let go and it swings back.
  function turnSun(seconds, inside, wind) {
    if (hand.turning) {
      sun.turn.value = clamp(sun.turn.value + hand.dx * 0.32, -150, 150);
      sun.lift.value = clamp(sun.lift.value - hand.dy * 0.12, -40, 50);
      sun.turn.speed = mix(sun.turn.speed, (hand.dx * 0.32) / seconds, 0.3);
    } else {
      sun.turn.target = clamp(wind * 1.2, -7, 7); // a page thrown fast makes the light sway
      sun.turn.step(seconds);
      sun.lift.step(seconds);
    }
    hand.dx = hand.dy = 0;
    sun.x.target = inside ? (hand.x / innerWidth - 0.5) * 0.24 : 0;
    sun.z.target = inside ? (hand.y / innerHeight - 0.5) * 0.24 : 0;
    return { turn: sun.turn.value, lift: sun.lift.value, lean: [sun.x.step(seconds), sun.z.step(seconds)] };
  }

  function wrongBytes(seconds) {
    while (wrong[0]?.age > 4.5) wrong.shift();
    for (const byte of wrong) {
      byte.age += seconds;
      byte.spring.target = byte.age < 3 ? 13 : 0;
      byte.height = byte.spring.step(seconds);
    }
    return wrong;
  }

  // The update under the hand comes forward.
  function liftPlate(seconds, point, tall) {
    const half = PLATE / 2, middles = plates(tall).map(({ x, z }) => ({ x: x + half, z: z + half }));
    const over = point ? middles.findIndex(({ x, z }) => Math.max(Math.abs(point[0] - x), Math.abs(point[1] - z)) < half + 4) : -1;
    lifts.forEach((lift, i) => (lift.target = i === over ? 5 : 0));
    return middles.map((m, i) => ({ ...m, half, height: lifts[i].step(seconds) })).filter((p) => Math.abs(p.height) > 0.02);
  }

  // After dark the hand carries a lamp.
  function carryLamp(seconds, point, moon) {
    if (point) [lamp.x.target, lamp.z.target] = point;
    lamp.glow.target = point ? moon * (hand.down ? 1.8 : 1) : 0;
    const glow = Math.max(0, lamp.glow.step(seconds));
    return { lamp: [lamp.x.step(seconds), 13, lamp.z.step(seconds)], lampColor: [2.6 * glow, 1.25 * glow, 0.5 * glow] };
  }

  return {
    hand,
    get active() { return water.live || wrong.length > 0; },
    // locate: finds a screen point on the field, or null. wind: scroll speed.
    step(seconds, { locate, now, tall, sunHeight, wind }) {
      if (hand.jump) last = null;
      hand.jump = false;
      hand.still += seconds;
      // A scroll sends the pointer away until the hand itself moves again.
      if (Math.abs(wind) > 0.1) hand.still = -Infinity;
      const point = hand.moved ? locate(hand.x, hand.y) : null;
      // Both ends are found with this frame's camera, so a scroll alone is not a stroke.
      const from = point && last && locate(...last);
      press(seconds, point, now);
      if (from && !hand.down && now.moon < 0.5) stroke(from, point, seconds);
      last = point && [hand.x, hand.y];
      water.step(seconds);

      const posts = [...standing(seconds, point, now, sunHeight), ...wrongBytes(seconds), ...liftPlate(seconds, now.updates > 0.95 && point, tall)];
      return { water, posts, moving: water.live || posts.length > 0, ...turnSun(seconds, point, wind), ...carryLamp(seconds, point, now.moon) };
    },
  };
}
