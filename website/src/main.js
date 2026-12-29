import "./age.js";
import gsap from "gsap";
import { ScrollTrigger } from "gsap/ScrollTrigger";
import { SplitText } from "gsap/SplitText";
import Lenis from "lenis";
import { camera, createRenderer, direction } from "./render.js";
import { build, HEIGHTS, PLATE, plates, SCENES, WALL, WALLS } from "./scenes.js";
import { DAY, light, paper, START } from "./day.js";
import { createReactions, mix } from "./react.js";

gsap.registerPlugin(ScrollTrigger, SplitText);

const $ = (s) => document.querySelector(s), all = (s) => [...document.querySelectorAll(s)];
const canvas = $("canvas");
const reduced = matchMedia("(prefers-reduced-motion: reduce)");
let stone, animation, lost = false;

// Keep the reader in the same section when motion or graphics availability changes.
function display() {
  const section = scrollY && all("section").find((s) => s.getBoundingClientRect().bottom > innerHeight / 2);
  animation?.revert();
  animation = null;
  document.documentElement.classList.add("still");
  if (!reduced.matches && !lost) {
    try {
      stone ??= createRenderer(canvas);
      if (stone && typeof OffscreenCanvas !== "undefined") {
        document.documentElement.classList.remove("still");
        animation = gsap.context(() => {});
        animation.add(run);
      }
    } catch (error) {
      animation?.revert();
      document.documentElement.classList.add("still");
      console.warn("Using the still page", error);
    }
  }
  if (section) section.scrollIntoView();
}

reduced.addEventListener("change", display);
canvas.addEventListener("webglcontextlost", (e) => {
  e.preventDefault();
  lost = true;
  stone = null;
  display();
});
canvas.addEventListener("webglcontextrestored", () => { lost = false; display(); });
display();

function run() {
  const controller = new AbortController(), { signal } = controller;
  let tall, scenes, free, quality = 1, slow = 0, laid = "";
  function resize() {
    const portrait = innerWidth < innerHeight;
    if (portrait !== tall) scenes = build(portrait);
    tall = portrait;
    free = $("h1").offsetTop;
    laid = "";
  }
  resize();
  const reactions = createReactions(signal), hand = reactions.hand;
  const lenis = new Lenis({ autoRaf: false, anchors: true });
  // On short screens the last panel scrolls off the top. Take the header with it.
  const header = $("header"), night = $("#night .copy");
  function placeHeader() {
    header.style.translate = `0 ${Math.min(0, night.getBoundingClientRect().top)}px`;
  }
  addEventListener("scroll", placeHeader, { signal });
  addEventListener("resize", placeHeader, { signal });
  placeHeader();
  lenis.on("scroll", ScrollTrigger.update);
  const scroll = (time) => lenis.raf(time * 1000);
  gsap.ticker.add(scroll);
  gsap.ticker.lagSmoothing(0);

  const now = { ...START }, dawn = { sun: -12, word: 0 };
  const day = gsap.timeline({ defaults: { ease: "sine.inOut" }, scrollTrigger: { start: 0, end: "max", scrub: true } });
  for (const { at, for: duration, ease, to } of DAY) day.to(now, { ...to, duration, ...(ease && { ease }) }, at);
  gsap.to(dawn, { sun: 0, word: 1, duration: 1.8, ease: "power2.out" });

  for (const section of all("section")) {
    // Words leave before they reach the header.
    if (section.nextElementSibling)
      gsap.fromTo(section.querySelector(".copy"), { opacity: 1 }, { opacity: 0, ease: "none", immediateRender: false, scrollTrigger: { trigger: section, start: "bottom 96%", end: "bottom 78%", scrub: true } });
    const scrollTrigger = { trigger: section, start: "top 45%", toggleActions: "play none none reverse" };
    const wait = section.id === "dawn" ? 0.15 : 0;
    SplitText.create(section.querySelector("h1, h2"), {
      type: "lines", mask: "lines", linesClass: "line", autoSplit: true,
      onSplit: (s) => gsap.from(s.lines, { yPercent: 105, duration: 0.75, delay: wait, stagger: 0.07, ease: "power4.out", scrollTrigger }),
    });
    // Only the opacity: what is hidden with `visibility` is not there for the Tab key and for a screen reader.
    gsap.from(section.querySelectorAll(".copy > :not(h1, h2)"), { opacity: 0, y: 10, duration: 0.6, delay: wait + 0.15, stagger: 0.06, ease: "power2.out", scrollTrigger });
  }

  addEventListener("resize", resize, { signal });
  document.fonts.ready.then(() => { if (!signal.aborted) resize(); });

  const dial = $(".dial"), dot = $(".dial circle"), clock = $(".dial .clock");
  // Which scroll position shows a given hour, so the dial can be turned by hand.
  const start = day.progress();
  const hours = Array.from({ length: 401 }, (_, i) => (day.progress(i / 400), now.hour));
  day.progress(start);
  let grabbed = null;
  dial.addEventListener("pointerdown", (e) => {
    if (e.button || !e.isPrimary) return;
    grabbed = { x: e.clientX, hour: now.hour, far: 0 };
    dial.setPointerCapture(e.pointerId);
  }, { signal });
  dial.addEventListener("pointermove", (e) => {
    if (!grabbed || !e.isPrimary || !e.buttons) return;
    const dx = e.clientX - grabbed.x;
    grabbed.far = Math.max(grabbed.far, Math.abs(dx));
    if (grabbed.far < 4) return;
    const hour = grabbed.hour + (dx / dial.clientWidth) * 15;
    const i = hours.findIndex((h) => h >= hour);
    lenis.scrollTo(((i < 0 ? 400 : i) / 400) * lenis.limit, { lerp: 0.16 });
  }, { signal });
  dial.addEventListener("pointercancel", () => (grabbed = null), { signal });
  dial.addEventListener("click", (e) => {
    if (grabbed?.far >= 4) { e.preventDefault(); e.stopPropagation(); }
    grabbed = null;
  }, { signal });
  dial.addEventListener("dragstart", (e) => e.preventDefault(), { signal });

  const wallNames = all(".walls li"), plateNames = all(".plates li");
  const place = (el, [x, y], shown, lift) => {
    el.style.opacity = Math.max(0, shown * 4 - 3);
    el.style.transform = `translate(${x}px, ${y}px)${lift ? " translateY(-100%)" : ""}`;
  };

  // Cap the ray budget on high-density displays. Recover after a run of fast frames.
  function resolution(w, h, delta) {
    if (delta > 24) slow = Math.max(0, slow) + 1;
    else slow = delta < 18 ? slow - 1 : Math.max(0, slow - 0.5);
    if (slow > 20) { quality = Math.max(0.67, quality * 0.82); slow = 0; }
    if (slow < -120) { quality = Math.min(1, quality / 0.82); slow = 0; }
    const scale = Math.min(devicePixelRatio, 2, Math.sqrt(2_100_000 / (w * h))) * quality;
    const W = Math.round(w * scale), H = Math.round(h * scale);
    if (canvas.width !== W || canvas.height !== H) { canvas.width = W; canvas.height = H; }
    return scale < 1.5 && quality === 1 ? 2 : 1;
  }

  // Place the name between the header and the headline. Leave room below the reliefs for their labels.
  function viewpoint(w, h) {
    const aspect = w / h, lens = 2.4;
    let { span, shiftX, shiftY } = now;
    if (tall) {
      shiftX = 0;
      const nameSpan = 190 * Math.max(1, (0.84 * w) / Math.max(60, free - 72));
      span = mix(span * 0.62, nameSpan, now.word);
      span = mix(span, 200 * Math.max(1, aspect * 2), now.updates);
      const below = 0.3 - 0.74 * Math.max(now.walls, now.updates * 0.8);
      shiftY = mix(below, 1.03 - (72 + free) / h, now.word);
      shiftY -= now.walls * Math.max(0, 740 - h) / 1150;
    } else {
      shiftY += now.word * Math.max(0, h / 2 + 18 - free) * 2 / h;
      span *= 1 + now.updates * Math.max(0, 540 - h) / 800;
    }
    shiftY += now.updates * Math.max(0, 740 - h) / (tall ? 1400 : 2000);
    const distance = (lens * span) / (2 * Math.min(aspect, 1.6));
    return { view: camera({ ...now, lens, distance, shiftX, shiftY }), lens, distance };
  }

  function lay(felt, time) {
    const levels = SCENES.map((s) => s === "word" ? now.word * dawn.word : now[s]);
    const key = levels.join() + ":" + now.wrong + (felt.moving ? ":" + time : "");
    if (key !== laid) {
      const wrong = now.wrong > 0.01 ? [{ x: 146.5, z: 136.5, height: 13 * now.wrong, half: 1 }] : [];
      const layers = [];
      levels.forEach((level, i) => {
        if (level > 0.001) layers.push({ scene: scenes[i], height: HEIGHTS[SCENES[i]], progress: level });
      });
      stone.lay(layers, felt.water, [...felt.posts, ...wrong]);
      laid = key;
    }
  }

  function lightScene(view, felt, height, lens, distance, samples, time) {
    const sunHeight = Math.min(90, height > 3 ? Math.max(3, height + felt.lift) : height);
    const { sun, sky, haze, ground } = light(sunHeight, now.moon);
    const from = direction(now.sunAzimuth + felt.turn, Math.max(sunHeight, 0.4));
    const aim = [from[0] + felt.lean[0] * from[1] ** 0.5, from[1], from[2] + felt.lean[1] * from[1] ** 0.5], long = Math.hypot(...aim);
    stone.draw({
      eye: view.eye, right: view.right, up: view.up, fwd: view.fwd, lens,
      sun: aim.map((v) => v / long), sunColor: sun, skyColor: sky, hazeColor: haze, lamp: felt.lamp, lampColor: felt.lampColor,
      soft: 0.026, far: distance, time: time % 64, samples,
    });

    const behind = paper(ground);
    document.body.style.setProperty("--behind", `rgb(${behind.colour})`);
    document.body.classList.toggle("day", behind.day);

    // Links lift off the page and throw their shadow where the stones do.
    const length = Math.min(2.4, aim[1] > 0 ? 0.7 / aim[1] : 2.4) / long;
    document.body.style.setProperty("--shadow-x", `${(-(aim[0] * view.right[0] + aim[2] * view.right[2]) * length).toFixed(2)}px`);
    document.body.style.setProperty("--shadow-y", `${((aim[0] * view.right[2] - aim[2] * view.right[0]) * length).toFixed(2)}px`);
    document.body.classList.toggle("turning", hand.turning);
  }

  function labels(view, w, h) {
    if (!now.walls && !now.updates && wallNames[0].style.opacity === "0" && plateNames[0].style.opacity === "0") return;
    const touched = view.ground(hand.x, hand.y, w, h);
    const wallOver = hand.moved && now.walls > 0.95 && touched ? WALLS.findIndex(({ z }) => touched[0] > 40 && Math.abs(touched[1] - z - WALL.wide / 2) < 18) : -1;
    wallNames.forEach((el, i) => el.classList.toggle("over", i === wallOver));
    WALLS.forEach(({ z }, i) => place(wallNames[i], view.project([WALL.x + 4, 0, z - 2], w, h), now.walls, true));
    plates(tall).forEach(({ x, z }, i) => place(plateNames[i], view.project(tall ? [x + PLATE + 4, 0, z] : [x, 0, z + PLATE + 7], w, h), now.updates, false));
  }

  let minute = -1;
  function showTime() {
    const minutes = Math.round(now.hour * 60) % 1440;
    if (minutes === minute) return;
    minute = minutes;
    const angle = Math.PI * (now.hour < 20 ? (now.hour - 5) / 15 : (now.hour - 20) / 8);
    dot.setAttribute("cx", 60 - 56 * Math.cos(angle));
    dot.setAttribute("cy", 58 - 56 * Math.sin(angle));
    clock.textContent = `${String((minutes / 60) | 0).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;
  }
  let last = start, settling = 0, opening = true;
  function frame(time, delta) {
    if (document.hidden) return;
    const seconds = Math.min(delta, 100) / 1000, progress = day.progress();
    // Give springs time to settle. Let ripples and the raised byte finish on their own.
    if (hand.down || hand.jump || hand.still === 0) settling = 2.5;
    if (last !== progress) settling = Math.max(settling, 1.5);
    if (laid && !opening && settling <= 0 && !reactions.active) return;
    last = progress;
    opening = dawn.word < 1;
    settling -= seconds;
    const w = canvas.clientWidth, h = canvas.clientHeight;
    const samples = resolution(w, h, delta), { view, lens, distance } = viewpoint(w, h);
    const height = now.sunHeight + dawn.sun;
    const locate = (x, y) => view.ground(x, y, w, h);
    const felt = reactions.step(seconds, { locate, now, tall, sunHeight: height, wind: lenis.velocity * 0.12 });
    lay(felt, time);
    lightScene(view, felt, height, lens, distance, samples, time);
    labels(view, w, h);
    showTime();
  }
  gsap.ticker.add(frame);
  return () => {
    controller.abort();
    gsap.ticker.remove(scroll);
    gsap.ticker.remove(frame);
    lenis.destroy();
    header.style.removeProperty("translate");
    document.body.classList.remove("day", "turning");
    for (const prop of ["--behind", "--shadow-x", "--shadow-y"]) document.body.style.removeProperty(prop);
    for (const label of [...wallNames, ...plateNames]) {
      label.style.removeProperty("opacity");
      label.style.removeProperty("transform");
    }
  };
}
