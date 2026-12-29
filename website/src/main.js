import "./age.js";
import gsap from "gsap";
import { ScrollTrigger } from "gsap/ScrollTrigger";
import { SplitText } from "gsap/SplitText";
import Lenis from "lenis";
import { camera, createRenderer, direction } from "./render.js";
import { build, HEIGHTS, PLATE, plates, SCENES, WALL, WALLS } from "./scenes.js";
import { DAY, light, paper, START } from "./day.js";
import { createReactions } from "./react.js";

gsap.registerPlugin(ScrollTrigger, SplitText);

const $ = (s) => document.querySelector(s), all = (s) => [...document.querySelectorAll(s)];
const canvas = $("canvas");
// Whoever asks for less motion gets the still page, the same as without WebGL.
let stone = matchMedia("(prefers-reduced-motion: reduce)").matches ? null : createRenderer(canvas);

if (stone) {
  document.documentElement.classList.remove("still");
  run();
}

function run() {
  const lenis = new Lenis({ autoRaf: false, anchors: true });
  // On short screens the last panel scrolls off the top. Take the header with it.
  const header = $("header"), night = $("#night .copy");
  function placeHeader() {
    header.style.translate = `0 ${Math.min(0, night.getBoundingClientRect().top)}px`;
  }
  addEventListener("scroll", placeHeader);
  addEventListener("resize", placeHeader);
  placeHeader();
  lenis.on("scroll", ScrollTrigger.update);
  gsap.ticker.add((time) => lenis.raf(time * 1000));
  gsap.ticker.lagSmoothing(0);

  const now = { ...START }, dawn = { sun: -12, word: 0 };
  const day = gsap.timeline({ defaults: { ease: "sine.inOut" }, scrollTrigger: { start: 0, end: "max", scrub: true } });
  for (const { at, for: duration, ease, to } of DAY) day.to(now, { ...to, duration, ...(ease && { ease }) }, at);
  gsap.to(dawn, { sun: 0, word: 1, duration: 3.4, ease: "power2.out" });

  for (const section of all("section")) {
    // Words leave before they reach the header.
    if (section.nextElementSibling)
      gsap.fromTo(section.querySelector(".copy"), { opacity: 1 }, { opacity: 0, ease: "none", immediateRender: false, scrollTrigger: { trigger: section, start: "bottom 96%", end: "bottom 78%", scrub: true } });
    const scrollTrigger = { trigger: section, start: "top 45%", toggleActions: "play none none reverse" };
    const wait = section.id === "dawn" ? 1.5 : 0;
    SplitText.create(section.querySelector("h1, h2"), {
      type: "lines", mask: "lines", linesClass: "line", autoSplit: true,
      onSplit: (s) => gsap.from(s.lines, { yPercent: 115, duration: 1.2, delay: wait, stagger: 0.09, ease: "power4.out", scrollTrigger }),
    });
    // Only the opacity: what is hidden with `visibility` is not there for the Tab key and for a screen reader.
    gsap.from(section.querySelectorAll(".copy > :not(h1, h2)"), { opacity: 0, y: 14, duration: 1, delay: wait + 0.35, stagger: 0.1, ease: "power2.out", scrollTrigger });
  }

  const reactions = createReactions(), hand = reactions.hand;
  let tall, scenes, free, quality = 1, slow = 0, laid = "";
  function resize() {
    if (tall !== innerWidth < innerHeight) scenes = build((tall = innerWidth < innerHeight));
    free = $("h1").offsetTop;
    laid = "";
  }
  resize();
  addEventListener("resize", resize);
  document.fonts.ready.then(resize);

  // Phones may drop the graphics context of a page left in the background.
  canvas.addEventListener("webglcontextlost", (e) => e.preventDefault());
  canvas.addEventListener("webglcontextrestored", () => { stone = createRenderer(canvas); laid = ""; });

  const dial = $(".dial"), dot = $(".dial circle"), clock = $(".dial .clock");
  // Which scroll position shows a given hour, so the dial can be turned by hand.
  const hours = Array.from({ length: 401 }, (_, i) => (day.progress(i / 400), now.hour));
  day.progress(0);
  let grabbed = null;
  dial.addEventListener("pointerdown", (e) => {
    if (e.button) return;
    grabbed = { x: e.clientX, hour: now.hour, far: 0 };
    dial.setPointerCapture(e.pointerId);
  });
  dial.addEventListener("pointermove", (e) => {
    if (!grabbed) return;
    const dx = e.clientX - grabbed.x;
    grabbed.far = Math.max(grabbed.far, Math.abs(dx));
    if (grabbed.far < 4) return;
    const hour = grabbed.hour + (dx / dial.clientWidth) * 15;
    const i = hours.findIndex((h) => h >= hour);
    lenis.scrollTo(((i < 0 ? 400 : i) / 400) * lenis.limit, { lerp: 0.16 });
  });
  dial.addEventListener("pointercancel", () => (grabbed = null));
  dial.addEventListener("click", (e) => {
    if (grabbed?.far >= 4) { e.preventDefault(); e.stopPropagation(); }
    grabbed = null;
  });
  dial.addEventListener("dragstart", (e) => e.preventDefault());

  const wallNames = all(".walls li"), plateNames = all(".plates li");
  const place = (el, [x, y], shown, lift) => {
    el.style.opacity = Math.max(0, shown * 4 - 3);
    el.style.transform = `translate(${x}px, ${y}px)${lift ? " translateY(-100%)" : ""}`;
  };

  gsap.ticker.add((time, delta) => {
    if (document.hidden) return;
    const w = canvas.clientWidth, h = canvas.clientHeight, aspect = w / h;

    // Trade sharpness for speed when frames run long.
    slow = delta > 24 ? slow + 1 : Math.max(0, slow - 0.5);
    if (slow > 20 && quality > 0.7) { quality *= 0.82; slow = 0; }
    const scale = Math.min(devicePixelRatio, 2) * quality, W = Math.round(w * scale), H = Math.round(h * scale);
    if (canvas.width !== W || canvas.height !== H) { canvas.width = W; canvas.height = H; }

    // A tall screen has no room beside the words, so the stones go above or below them. The name fits in between the
    // header and the headline.
    const named = tall && now.word > 0.5, header = 72;
    const span = tall ? (named ? 190 * Math.max(1, (0.84 * w) / Math.max(60, free - header)) : now.updates > 0.5 ? 200 * Math.max(1, aspect * 2) : now.span * 0.62) : now.span;
    const lens = 2.4, distance = (lens * span) / (2 * Math.min(aspect, 1.6)), below = Math.max(now.walls, now.updates * 0.8);
    const view = camera({ ...now, lens, distance, ...(tall && { shiftX: 0, shiftY: named ? 1.03 - (header + free) / h : 0.3 - 0.74 * below }) });

    const height = now.sunHeight + dawn.sun + Math.sin(time * 0.21) * 0.5;
    const locate = (x, y) => view.ground(x, y, w, h);
    const felt = reactions.step(Math.min(delta, 100) / 1000, { locate, now, tall, sunHeight: height, wind: lenis.velocity * 0.12 });
    const wrong = now.wrong > 0.01 ? [{ x: 146.5, z: 136.5, height: 13 * now.wrong, half: 1 }] : [];

    const progress = { ...now, word: now.word * dawn.word };
    const layers = SCENES.filter((s) => progress[s] > 0.001).map((s) => ({ scene: scenes[SCENES.indexOf(s)], height: HEIGHTS[s], progress: progress[s] }));
    const key = SCENES.map((s) => progress[s]).join() + now.wrong + (felt.moving ? time : "");
    if (key !== laid) stone.lay(layers, felt.water, [...felt.posts, ...wrong]);
    laid = key;

    const sunHeight = Math.min(90, height > 3 ? Math.max(3, height + felt.lift) : height);
    const { sun, sky, haze, ground } = light(sunHeight, now.moon);
    const from = direction(now.sunAzimuth + felt.turn + Math.sin(time * 0.17) * 2.5, Math.max(sunHeight, 0.4));
    const aim = [from[0] + felt.lean[0] * from[1] ** 0.5, from[1], from[2] + felt.lean[1] * from[1] ** 0.5], long = Math.hypot(...aim);
    stone.draw({
      eye: view.eye, right: view.right, up: view.up, fwd: view.fwd, lens,
      sun: aim.map((v) => v / long), sunColor: sun, skyColor: sky, hazeColor: haze, lamp: felt.lamp, lampColor: felt.lampColor,
      soft: 0.026, far: distance, time: time % 64, samples: scale < 1.5 && quality === 1 ? 2 : 1,
    });

    const behind = paper(ground);
    document.body.style.setProperty("--behind", `rgb(${behind.colour})`);
    document.body.classList.toggle("day", behind.day);

    // Links lift off the page and throw their shadow where the stones do.
    const length = Math.min(2.4, aim[1] > 0 ? 0.7 / aim[1] : 2.4) / long;
    document.body.style.setProperty("--shadow-x", `${(-(aim[0] * view.right[0] + aim[2] * view.right[2]) * length).toFixed(2)}px`);
    document.body.style.setProperty("--shadow-y", `${((aim[0] * view.right[2] - aim[2] * view.right[0]) * length).toFixed(2)}px`);
    document.body.classList.toggle("turning", hand.turning);

    const touched = view.ground(hand.x, hand.y, w, h);
    const wallOver = hand.moved && now.walls > 0.95 && touched ? WALLS.findIndex(({ z }) => touched[0] > 40 && Math.abs(touched[1] - z - WALL.wide / 2) < 18) : -1;
    wallNames.forEach((el, i) => el.classList.toggle("over", i === wallOver));
    WALLS.forEach(({ z }, i) => place(wallNames[i], view.project([WALL.x + 4, 0, z - 2], w, h), now.walls, true));
    plates(tall).forEach(({ x, z }, i) => place(plateNames[i], view.project(tall ? [x + PLATE + 4, 0, z] : [x, 0, z + PLATE + 7], w, h), now.updates, false));

    const angle = Math.PI * (now.hour < 20 ? (now.hour - 5) / 15 : (now.hour - 20) / 8);
    dot.setAttribute("cx", 60 - 56 * Math.cos(angle));
    dot.setAttribute("cy", 58 - 56 * Math.sin(angle));
    const minutes = Math.round(now.hour * 60) % 1440;
    clock.textContent = `${String((minutes / 60) | 0).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;
  });
}
