import { GRID } from "./render.js";
import { LETTERS, WORD } from "./letters.js";
import relief from "./relief.json" with { type: "json" };

// Write the field directly. Even one bit of canvas colour noise can cast a shadow.
function paint(draw) {
  const scene = new Uint8Array(GRID * GRID * 4);
  draw((x, z, width, depth, height, when = 0, dark = 0) => {
    const h = Math.round(height * 255), start = Math.round(when * 255);
    for (let row = z; row < z + depth; row++) {
      let i = (row * GRID + x) * 4;
      for (let col = 0; col < width; col++, i += 4) {
        scene[i] = h;
        scene[i + 1] = start;
        scene[i + 2] = dark * 255;
      }
    }
  });
  return scene;
}

function word(tall) {
  const rows = tall ? ["NO", "M", "ON"] : [WORD];
  const size = tall ? 66 : 42, step = size + (tall ? 6 : 4);
  // Only the outlines need a canvas. Read coverage alone, never the colour.
  const c = new OffscreenCanvas(GRID, GRID).getContext("2d", { willReadFrequently: true });
  return paint((rect) => {
    let i = 0;
    rows.forEach((row, y) => {
      const x0 = (GRID - row.length * step + step - size) / 2, y0 = (GRID - rows.length * step + step - size) / 2 + y * step;
      for (const [x, letter] of [...row].entries()) {
        const left = Math.round(x0 + x * step), top = Math.round(y0), when = (i++ / WORD.length) * 0.9;
        c.setTransform(size / 100, 0, 0, size / 100, left, top);
        c.fill(new Path2D(LETTERS[letter]), "evenodd");
        const mask = c.getImageData(left, top, size, size).data;
        for (let j = 0; j < size * size; j++) {
          if (mask[j * 4 + 3] >= 128) rect(left + j % size, top + Math.floor(j / size), 1, 1, 1, when);
        }
      }
    });
  });
}

// Odd numbers add up to squares: 1, 3, 5, 7 ... each one an L around the last.
export const STEP = 24, STEPS = 7;
const growth = () =>
  paint((rect) => {
    const x = (GRID - STEP * STEPS) / 2, y = x + STEP * STEPS;
    for (let n = STEPS; n--; ) {
      const side = (n + 1) * STEP;
      rect(x, y - side, side, side, 1, n / STEPS);
    }
  });

// One wall per contender. Its height is the size of its patch, so its shadow is too.
export const WALLS = [
  { mb: 269.06, z: 58 },
  { mb: 210.44, z: 98 },
  { mb: 153.1, z: 138 },
  { mb: 140.7, z: 178 },
];
export const WALL = { x: 52, wide: 22, high: 38 };
const walls = () =>
  paint((rect) =>
    WALLS.forEach(({ mb, z }, i) => rect(WALL.x, z, 3, WALL.wide, mb / WALLS[0].mb, i * 0.12)),
  );

const plain = () => paint(() => {});

export const PLATE = 64;
export function plates(tall) {
  const gap = 14, start = (GRID - 3 * PLATE - 2 * gap) / 2, mid = (GRID - PLATE) / 2;
  return ["software", "android", "weights"].map((name, i) => {
    const along = start + i * (PLATE + gap);
    return { name, x: tall ? 38 : along, z: tall ? along : mid };
  });
}
function updates(tall) {
  return paint((rect) => {
    for (const { name, x, z } of plates(tall)) {
      const map = Uint8Array.from(atob(relief[name].map), (ch) => ch.charCodeAt(0));
      // Every weight moves a little, so the flip rate is stretched to show its grain.
      const height = name === "weights" ? (v) => Math.max(0, Math.min(1, (v - 40) / 90)) : (v) => v / 255;
      map.forEach((v, i) => {
        const cx = i % PLATE, cz = (i / PLATE) | 0;
        rect(x + cx, z + cz, 1, 1, 0.12 + 0.88 * height(v), (cx + cz) / (PLATE * 2.4));
      });
    }
  });
}

// Two dark bars and a post. The third stroke of the letter is its shadow.
export const MARK = { size: 100, x: 78, z: 78 };
const mark = () =>
  paint((rect) => {
    const { size, x, z } = MARK;
    const width = size * 0.3;
    rect(x, z, width, size, 0.02, 0, 1);
    rect(x + size - width, z, width, size, 0.02, 0, 1);
    rect(x, z, width, width, 1, 0.3, 1);
  });

export const SCENES = ["word", "growth", "walls", "plain", "updates", "mark"];
export const HEIGHTS = { word: 9, growth: 11, walls: WALL.high, plain: 1, updates: 9, mark: 40 };
export const build = (tall) => [word(tall), growth(), walls(), plain(), updates(tall), mark()];
