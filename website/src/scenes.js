import { GRID } from "./render.js";
import { LETTERS, WORD } from "./letters.js";
import relief from "./relief.json";

// A scene is a GRID x GRID picture: red is height, green is when the stone
// rises (0 first, 255 last), blue marks dark stone.
function paint(draw) {
  const c = new OffscreenCanvas(GRID, GRID).getContext("2d", { willReadFrequently: true });
  c.fillStyle = "#000";
  c.fillRect(0, 0, GRID, GRID);
  draw(c, (height, when = 0, dark = 0) => (c.fillStyle = `rgb(${height * 255} ${when * 255} ${dark * 255})`));
  return new Uint8Array(c.getImageData(0, 0, GRID, GRID).data.buffer);
}

// Curves come out with soft edges; stones are either there or not.
function crisp(scene) {
  for (let i = 0; i < scene.length; i += 4) {
    scene[i + 1] = scene[i] && (scene[i + 1] / scene[i]) * 255;
    scene[i] = scene[i] > 127 ? 255 : 0;
  }
  return scene;
}

function word(tall) {
  const rows = tall ? ["NO", "M", "ON"] : [WORD];
  const size = tall ? 66 : 42, step = size + (tall ? 6 : 4);
  return crisp(paint((c, stone) => {
    let i = 0;
    rows.forEach((row, y) => {
      const x0 = (GRID - row.length * step + step - size) / 2, y0 = (GRID - rows.length * step + step - size) / 2 + y * step;
      for (const [x, letter] of [...row].entries()) {
        c.setTransform(size / 100, 0, 0, size / 100, Math.round(x0 + x * step), Math.round(y0));
        stone(1, (i++ / WORD.length) * 0.9);
        c.fill(new Path2D(LETTERS[letter]), "evenodd");
      }
    });
    c.resetTransform();
  }));
}

// Odd numbers add up to squares: 1, 3, 5, 7 ... each one an L around the last.
export const STEP = 24, STEPS = 7;
const growth = () =>
  paint((c, stone) => {
    const x = (GRID - STEP * STEPS) / 2, y = x + STEP * STEPS;
    for (let n = STEPS; n--; ) {
      stone(1, n / STEPS);
      c.fillRect(x, y - (n + 1) * STEP, (n + 1) * STEP, (n + 1) * STEP);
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
  paint((c, stone) =>
    WALLS.forEach(({ mb, z }, i) => {
      stone(mb / WALLS[0].mb, i * 0.12);
      c.fillRect(WALL.x, z, 3, WALL.wide);
    }),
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
  return paint((c, stone) => {
    for (const { name, x, z } of plates(tall)) {
      const map = Uint8Array.from(atob(relief[name].map), (ch) => ch.charCodeAt(0));
      // Every weight moves a little, so the flip rate is stretched to show its grain.
      const height = name === "weights" ? (v) => Math.max(0, Math.min(1, (v - 40) / 90)) : (v) => v / 255;
      map.forEach((v, i) => {
        const cx = i % PLATE, cz = (i / PLATE) | 0;
        stone(0.12 + 0.88 * height(v), (cx + cz) / (PLATE * 2.4));
        c.fillRect(x + cx, z + cz, 1, 1);
      });
    }
  });
}

// Two dark bars and a post. The third stroke of the letter is its shadow.
export const MARK = { size: 100, x: 78, z: 78 };
const mark = () =>
  paint((c, stone) => {
    const { size, x, z } = MARK;
    stone(0.02, 0, 1);
    c.fillRect(x, z, size * 0.3, size);
    c.fillRect(x + size * 0.7, z, size * 0.3, size);
    stone(1, 0.3, 1);
    c.fillRect(x, z, size * 0.3, size * 0.3);
  });

export const SCENES = ["word", "growth", "walls", "plain", "updates", "mark"];
export const HEIGHTS = { word: 9, growth: 11, walls: WALL.high, plain: 1, updates: 9, mark: 40 };
export const build = (tall) => [word(tall), growth(), walls(), plain(), updates(tall), mark()];
