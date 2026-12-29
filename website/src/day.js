// One day, written down once: where the sun, the camera and the stones are.
// Numbers in `at` are screens scrolled. Everything in between is interpolated.
export const START = {
  hour: 5.67, sunAzimuth: 72, sunHeight: 7, moon: 0,
  x: 128, z: 128, azimuth: 0, elevation: 50, span: 272, shiftX: 0, shiftY: 0.24,
  word: 1, growth: 0, walls: 0, updates: 0, mark: 0, wrong: 0,
};

export const DAY = [
  // dawn: walk in while the sun clears the horizon
  { at: 0, for: 1.1, to: { hour: 6.8, sunAzimuth: 58, sunHeight: 14, azimuth: -16, elevation: 38, span: 262 } },
  { at: 1.1, for: 0.8, to: { hour: 7.4, word: 0, sunAzimuth: 118, sunHeight: 17, azimuth: 30, elevation: 40, span: 340, shiftX: 0.6, shiftY: 0.2 } },
  // morning: the square grows by one L at a time
  { at: 1.7, for: 1.9, ease: "none", to: { growth: 1 } },
  { at: 1.9, for: 1.8, ease: "none", to: { hour: 10.2, sunHeight: 30, azimuth: 44 } },
  // noon: straight down on a finished square, no shadow anywhere
  { at: 3.7, for: 1, to: { hour: 12, sunAzimuth: 0, sunHeight: 90, azimuth: 0, elevation: 89, span: 96, shiftX: 0, shiftY: 0 } },
  // one wrong byte, and the light that gives it away
  { at: 5, for: 0.3, to: { wrong: 1 } },
  { at: 4.9, for: 1.1, to: { hour: 13.8, sunAzimuth: -58, sunHeight: 23 } },
  { at: 6.2, for: 0.3, to: { wrong: 0 } },
  // afternoon: the sun sinks and every wall pays for its height
  { at: 6.4, for: 0.7, to: { growth: 0, hour: 14.6, sunAzimuth: -90, sunHeight: 50, elevation: 64, span: 392, x: 140, z: 128, shiftX: 0.42, shiftY: -0.06 } },
  { at: 6.7, for: 0.6, to: { walls: 1 } },
  { at: 7.2, for: 1.2, to: { hour: 17.4, sunHeight: 13.5 } },
  // golden hour: three real updates
  { at: 8.9, for: 0.7, to: { walls: 0, hour: 18.2, sunAzimuth: -64, sunHeight: 13, elevation: 46, span: 268, x: 128, z: 128, shiftX: 0, shiftY: -0.15 } },
  { at: 9.2, for: 0.8, to: { updates: 1 } },
  { at: 9.8, for: 1.6, ease: "none", to: { hour: 19.4, sunAzimuth: -78, sunHeight: 6, azimuth: 9 } },
  // night: the old, the new, and the shadow that joins them
  { at: 11.4, for: 0.6, to: { updates: 0, hour: 20.4, sunHeight: -5, azimuth: 0, elevation: 89, span: 300, shiftX: 0.42, shiftY: 0 } },
  { at: 12, for: 0.01, to: { sunAzimuth: -118, sunHeight: 9 } },
  { at: 12, for: 0.5, to: { mark: 1, moon: 1 } },
  { at: 12.2, for: 1.1, to: { hour: 24, sunAzimuth: -135, sunHeight: 22 } },
];

const shown = (v) => v ** (1 / 2.2);
// What the screen shows of the ground: whether words on it are dark, and the colour behind them. That is the ground's own,
// as far towards white or black as they need for 5.5 to 1. Between day and night neither ink can be read on it alone.
export function paper(ground) {
  const seen = ground.map((v) => 1 - Math.exp(-1.55 * v)), shine = 0.2126 * seen[0] + 0.7152 * seen[1] + 0.0722 * seen[2];
  const [r, g, b] = seen.map(shown), day = 0.3 * r + 0.6 * g + 0.1 * b > 0.5;
  const colour = seen.map((v) => (day ? 1 - (1 - v) * Math.min(1, 0.729 / (1 - shine)) : v * Math.min(1, 0.123 / shine)));
  return { day, colour: colour.map((v) => Math.round(255 * shown(v))) };
}

const mix = (a, b, t) => a.map((v, i) => v + (b[i] - v) * t);
// [sun height, colour of the sun, colour of the open sky]
const LIGHT = [
  [-5, [0, 0, 0], [0.016, 0.024, 0.07]],
  [1, [1.1, 0.3, 0.1], [0.06, 0.075, 0.24]],
  [7, [3, 1.26, 0.52], [0.11, 0.155, 0.41]],
  [16, [2.7, 1.72, 1.06], [0.17, 0.24, 0.5]],
  [34, [1.8, 1.48, 1.18], [0.25, 0.33, 0.56]],
  [90, [1.26, 1.2, 1.17], [0.5, 0.54, 0.65]],
];
const MOON = [[0.13, 0.205, 0.47], [0.009, 0.015, 0.05]];

export function light(height, moon) {
  let i = 1;
  while (i < LIGHT.length - 1 && height > LIGHT[i][0]) i++;
  const [a, b] = [LIGHT[i - 1], LIGHT[i]], t = Math.min(1, Math.max(0, (height - a[0]) / (b[0] - a[0])));
  const night = LIGHT[0];
  const sun = moon ? mix(night[1], MOON[0], moon) : mix(a[1], b[1], t);
  const sky = moon ? mix(night[2], MOON[1], moon) : mix(a[2], b[2], t);
  const ground = sun.map((v, k) => 0.8 * (v * Math.max(0, Math.sin((height * Math.PI) / 180)) + sky[k]));
  return { sun, sky, haze: mix(ground, sky, 0.35), ground };
}
