// The configure page. The settings model lives in config-core.js; this file is the page around it.
import * as core from "./config-core.js?v=4";

const $ = (selector, root = document) => root.querySelector(selector);
const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

let settings = readSettingsFromAddress();
let samples = [];

// ── Settings from the address ─────────────────────────────────────────────
// Opened from the app's Configure button, the address is /drama/<settings>/configure. Without
// settings there, the options saved in this browser come back.

function readSettingsFromAddress() {
  const match = location.pathname.match(/\/drama\/([A-Za-z0-9_-]{8,})\/configure\/?$/);
  if (!match) {
    try {
      return core.decodeSettings(readSaved());
    } catch {
      return core.defaultSettings();
    }
  }
  try {
    return core.decodeSettings(match[1]);
  } catch {
    queueMicrotask(() => toast("This link's settings couldn't be read, so these are the defaults."));
    return core.defaultSettings();
  }
}

function readSaved() {
  try {
    return localStorage.getItem("drama-settings") || "";
  } catch {
    return "";  // storage is blocked in this browser
  }
}

// ── Countries ─────────────────────────────────────────────────────────────

const list = $("#country-list");
const template = $("#country-template");

function renderCountries() {
  list.replaceChildren(...settings.countries.map((country, index) => countryItem(country, index)));
}

function countryItem(country, index) {
  const info = core.COUNTRIES.find((c) => c.id === country.id);
  const item = template.content.firstElementChild.cloneNode(true);
  item.dataset.id = country.id;
  item.classList.toggle("is-off", !country.enabled);
  $(".country-code", item).textContent = info.code;
  $(".country-name", item).textContent = info.name;

  const handle = $(".handle", item);
  handle.setAttribute("aria-label", `Move ${info.name}: drag, or use the up and down arrow keys`);
  handle.addEventListener("pointerdown", (event) => startDrag(event, item));
  handle.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
    event.preventDefault();
    const from = settings.countries.findIndex((c) => c.id === country.id);
    const to = from + (event.key === "ArrowUp" ? -1 : 1);
    if (to < 0 || to >= settings.countries.length) return;
    moveCountry(from, to, { animate: false, focus: ".handle" });  // keyboard moves never animate
  });

  const [up, down] = item.querySelectorAll(".arrow");
  up.setAttribute("aria-label", `Move ${info.name} up`);
  down.setAttribute("aria-label", `Move ${info.name} down`);
  up.disabled = index === 0;
  down.disabled = index === settings.countries.length - 1;
  for (const arrow of [up, down]) {
    arrow.addEventListener("click", () => {
      const from = settings.countries.findIndex((c) => c.id === country.id);
      const to = from + Number(arrow.dataset.move);
      if (to < 0 || to >= settings.countries.length) return;
      moveCountry(from, to, { animate: true, focus: `.arrow[data-move="${arrow.dataset.move}"]` });
    });
  }

  const toggle = $(".country-on", item);
  toggle.checked = country.enabled;
  toggle.setAttribute("aria-label", `Show ${info.short} rows`);
  toggle.addEventListener("change", () => {
    country.enabled = toggle.checked;
    if (country.enabled && !country.series.length && !country.movies.length) {
      country.series = core.SERIES_LISTS.map((l) => l.id);
      country.movies = core.MOVIE_LISTS.map((l) => l.id);
      syncChips(item, country);
    }
    item.classList.toggle("is-off", !country.enabled);
    syncChips(item, country);
    changed();
  });

  for (const group of item.querySelectorAll(".chips")) {
    const kind = group.dataset.kind;
    const lists = kind === "series" ? core.SERIES_LISTS : core.MOVIE_LISTS;
    group.setAttribute("aria-label", `${info.short} ${kind === "series" ? "drama" : "movie"} rows`);
    for (const entry of lists) {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "chip";
      chip.dataset.list = entry.id;
      chip.textContent = entry.label;
      chip.addEventListener("click", () => {
        const chosen = country[kind];
        country[kind] = chosen.includes(entry.id)
          ? chosen.filter((id) => id !== entry.id)
          : lists.filter((l) => chosen.includes(l.id) || l.id === entry.id).map((l) => l.id);
        if (!country.series.length && !country.movies.length) {
          country.enabled = false;
          toggle.checked = false;
          item.classList.add("is-off");
        } else if (!country.enabled) {
          country.enabled = true;
          toggle.checked = true;
          item.classList.remove("is-off");
        }
        syncChips(item, country);
        changed();
      });
      group.append(chip);
    }
  }
  syncChips(item, country);
  return item;
}

function syncChips(item, country) {
  for (const group of item.querySelectorAll(".chips")) {
    const chosen = country[group.dataset.kind];
    for (const chip of group.querySelectorAll(".chip")) {
      chip.setAttribute("aria-pressed", String(country.enabled && chosen.includes(chip.dataset.list)));
    }
  }
}

/** Move a country; with animate, the cards glide to their new places (FLIP). */
function moveCountry(from, to, { animate, focus }) {
  const before = new Map([...list.children].map((el) => [el.dataset.id, el.getBoundingClientRect().top]));
  const movedId = settings.countries[from].id;
  settings = core.moveCountry(settings, from, to);
  renderCountries();
  if (animate && !reducedMotion.matches) {
    for (const el of list.children) {
      const delta = before.get(el.dataset.id) - el.getBoundingClientRect().top;
      if (!delta) continue;
      el.animate(
        [{ transform: `translateY(${delta}px)` }, { transform: "translateY(0)" }],
        { duration: 220, easing: "cubic-bezier(0.77, 0, 0.175, 1)" },
      );
    }
  }
  const moved = list.querySelector(`[data-id="${movedId}"]`);
  const target = $(focus, moved);
  (target && !target.disabled ? target : $(".handle", moved)).focus({ preventScroll: true });
  changed();
}

// ── Drag to reorder ───────────────────────────────────────────────────────
// Pointer capture keeps the drag alive when the finger leaves the handle; a second finger is
// ignored; the others slide aside while you drag; near the screen's edges the page scrolls.

let drag = null;

function startDrag(event, item) {
  if (drag || event.button > 0) return;
  event.preventDefault();
  const handle = event.currentTarget;
  handle.setPointerCapture(event.pointerId);
  const items = [...list.children];
  const scrollY = window.scrollY;
  const rects = items.map((el) => {
    const r = el.getBoundingClientRect();
    return { top: r.top + scrollY, height: r.height };
  });
  const from = items.indexOf(item);
  const gap = items.length > 1 ? rects[1].top - (rects[0].top + rects[0].height) : 12;
  drag = {
    item, items, rects, from, to: from, handle,
    pointerId: event.pointerId,
    startY: event.clientY + scrollY,
    lastClientY: event.clientY,
    shift: rects[from].height + gap,
    frame: 0,
  };
  item.classList.add("is-dragging");
  list.classList.add("is-sorting");
  handle.addEventListener("pointermove", onDragMove);
  handle.addEventListener("pointerup", endDrag);
  handle.addEventListener("pointercancel", endDrag);
  drag.frame = requestAnimationFrame(autoScroll);
}

function onDragMove(event) {
  if (!drag || event.pointerId !== drag.pointerId) return;
  drag.lastClientY = event.clientY;
  layoutDrag();
}

function layoutDrag() {
  const pageY = drag.lastClientY + window.scrollY;
  const dy = pageY - drag.startY;
  drag.item.style.transform = `translateY(${dy}px) scale(1.015)`;
  const own = drag.rects[drag.from];
  const center = own.top + own.height / 2 + dy;
  let to = drag.from;
  drag.rects.forEach((r, i) => {
    const middle = r.top + r.height / 2;
    if (i > drag.from && center > middle) to = Math.max(to, i);
    if (i < drag.from && center < middle) to = Math.min(to, i);
  });
  drag.to = to;
  drag.items.forEach((el, i) => {
    if (el === drag.item) return;
    let offset = 0;
    if (i > drag.from && i <= to) offset = -drag.shift;
    if (i < drag.from && i >= to) offset = drag.shift;
    el.style.transform = offset ? `translateY(${offset}px)` : "";
  });
}

function autoScroll() {
  if (!drag) return;
  const edge = 72;
  const y = drag.lastClientY;
  let speed = 0;
  if (y < edge) speed = -Math.ceil((edge - y) / 6);
  else if (y > window.innerHeight - edge) speed = Math.ceil((y - (window.innerHeight - edge)) / 6);
  if (speed) {
    window.scrollBy(0, speed);
    layoutDrag();
  }
  drag.frame = requestAnimationFrame(autoScroll);
}

function endDrag(event) {
  if (!drag || event.pointerId !== drag.pointerId) return;
  cancelAnimationFrame(drag.frame);
  const { item, items, from, to, handle } = drag;
  handle.removeEventListener("pointermove", onDragMove);
  handle.removeEventListener("pointerup", endDrag);
  handle.removeEventListener("pointercancel", endDrag);
  const settledTop = item.getBoundingClientRect().top;
  const id = item.dataset.id;
  drag = null;
  list.classList.remove("is-sorting");
  for (const el of items) el.style.transform = "";
  item.classList.remove("is-dragging");

  if (to !== from) settings = core.moveCountry(settings, from, to);
  renderCountries();
  const placed = list.querySelector(`[data-id="${id}"]`);
  const delta = settledTop - placed.getBoundingClientRect().top;
  if (delta && !reducedMotion.matches) {
    placed.animate(
      [{ transform: `translateY(${delta}px)` }, { transform: "translateY(0)" }],
      { duration: 220, easing: "cubic-bezier(0.23, 1, 0.32, 1)" },
    );
  }
  $(".handle", placed).focus({ preventScroll: true });
  if (to !== from) changed();
}

// ── Extra rows ────────────────────────────────────────────────────────────

for (const [id, name] of [["#trending-row", "trending"], ["#top-row", "top"]]) {
  const row = $(id);
  row.checked = settings[name];
  row.addEventListener("change", () => {
    settings[name] = row.checked;
    changed();
  });
}

// ── Posters ───────────────────────────────────────────────────────────────

const templateBox = $("#template-box");
const templateField = $("#template");
const templateError = $("#template-error");

for (const radio of document.querySelectorAll('input[name="poster"]')) {
  radio.checked = radio.value === settings.poster;
  radio.addEventListener("change", () => {
    settings.poster = radio.value;
    templateBox.hidden = settings.poster !== "custom";
    if (settings.poster === "custom" && !settings.template) templateField.focus();
    changed();
  });
}
templateBox.hidden = settings.poster !== "custom";
templateField.value = settings.template;
templateField.addEventListener("input", () => {
  settings.template = templateField.value;
  changed();
});

for (const token of document.querySelectorAll(".token")) {
  token.addEventListener("click", () => {
    const start = templateField.selectionStart ?? templateField.value.length;
    const end = templateField.selectionEnd ?? start;
    const value = token.dataset.token;
    templateField.setRangeText(value, start, end, "end");
    templateField.focus();
    settings.template = templateField.value;
    changed();
  });
}
for (const example of document.querySelectorAll("[data-example]")) {
  example.addEventListener("click", () => {
    templateField.value = example.dataset.example;
    settings.template = templateField.value;
    templateField.focus();
    changed();
  });
}

const previewRow = $("#preview-row");
let previewKey = "";

function renderPreview() {
  const urls = samples.map((title) => core.posterFor(settings, title));
  const key = JSON.stringify(urls);
  if (key === previewKey) return;
  previewKey = key;
  previewRow.replaceChildren(...(samples.length ? samples : [null, null, null]).map((title, i) => {
    const frame = document.createElement("div");
    frame.className = "poster is-loading";
    if (!title) return frame;
    const url = urls[i];
    if (!url) {
      frame.classList.remove("is-loading");
      frame.append(note("Fix the poster link to see it here."));
      return frame;
    }
    const img = new Image();
    img.alt = `${title.name} poster`;
    img.decoding = "async";
    img.referrerPolicy = "no-referrer";
    img.addEventListener("load", () => {
      frame.classList.remove("is-loading");
      img.classList.add("is-loaded");
    });
    img.addEventListener("error", () => {
      frame.classList.remove("is-loading");
      img.remove();
      frame.append(note(settings.poster === "custom" ? "Your link gave no image for this title." : "No poster yet."));
    });
    img.src = url;
    frame.append(img);
    return frame;
  }));
}

function note(text) {
  const p = document.createElement("p");
  p.className = "poster-note";
  p.textContent = text;
  return p;
}

async function loadSamples() {
  try {
    const response = await fetch("/drama/api/samples", { headers: { Accept: "application/json" } });
    samples = (await response.json()).titles || [];
  } catch {
    samples = [];
  }
  previewKey = "";
  renderPreview();
}

// ── Keys ──────────────────────────────────────────────────────────────────

const tmdbField = $("#tmdb-key");
const mdblistField = $("#mdblist-key");
const tmdbStatus = $("#tmdb-status");
const mdblistStatus = $("#mdblist-status");
tmdbField.value = settings.tmdbKey;
mdblistField.value = settings.mdblistKey;

function setStatus(element, text, state) {
  element.textContent = text;
  element.className = `key-status${state ? ` is-${state}` : ""}`;
}

for (const [field, kind, status] of [[tmdbField, "tmdb", tmdbStatus], [mdblistField, "mdblist", mdblistStatus]]) {
  field.addEventListener("input", () => {
    settings[kind === "tmdb" ? "tmdbKey" : "mdblistKey"] = field.value;
    const problem = core.keyProblem(kind, field.value);
    field.setAttribute("aria-invalid", String(Boolean(problem)));
    setStatus(status, problem || "", problem ? "bad" : "");
    changed();
  });
}

for (const button of document.querySelectorAll(".reveal")) {
  button.addEventListener("click", () => {
    const field = document.getElementById(button.dataset.reveal);
    const showing = field.type === "text";
    field.type = showing ? "password" : "text";
    button.textContent = showing ? "Show" : "Hide";
    button.setAttribute("aria-pressed", String(!showing));
  });
}

$("#check-tmdb").addEventListener("click", async () => {
  const key = tmdbField.value.trim();
  if (!key) return setStatus(tmdbStatus, "Paste a key first.", "bad");
  const problem = core.keyProblem("tmdb", key);
  if (problem) return setStatus(tmdbStatus, problem, "bad");
  setStatus(tmdbStatus, "Asking TMDB…", "busy");
  const v4 = key.startsWith("eyJ");
  const url = "https://api.themoviedb.org/3/configuration" + (v4 ? "" : `?api_key=${encodeURIComponent(key)}`);
  try {
    const response = await fetch(url, {
      headers: v4 ? { Authorization: `Bearer ${key}`, Accept: "application/json" } : { Accept: "application/json" },
      referrerPolicy: "no-referrer",
    });
    if (response.ok) setStatus(tmdbStatus, "TMDB accepted this key.", "ok");
    else if (response.status === 401) setStatus(tmdbStatus, "TMDB didn't accept this key.", "bad");
    else setStatus(tmdbStatus, `TMDB answered ${response.status}. Try again in a minute.`, "bad");
  } catch {
    setStatus(tmdbStatus, "Couldn't reach TMDB. Check your connection and try again.", "bad");
  }
});

$("#check-mdblist").addEventListener("click", async () => {
  const key = mdblistField.value.trim();
  if (!key) return setStatus(mdblistStatus, "Paste a key first.", "bad");
  const problem = core.keyProblem("mdblist", key);
  if (problem) return setStatus(mdblistStatus, problem, "bad");
  setStatus(mdblistStatus, "Asking MDBList…", "busy");
  try {
    const response = await fetch("/drama/api/check-mdblist", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key }),
    });
    const result = await response.json();
    if (result.ok) {
      const limit = Number(result.limit);
      const used = Number(result.used);
      const detail = Number.isFinite(limit) ? ` ${limit.toLocaleString()} requests a day, ${Number.isFinite(used) ? used.toLocaleString() : "?"} used today.` : "";
      setStatus(mdblistStatus, `MDBList accepted this key.${detail}`, "ok");
    } else {
      setStatus(mdblistStatus, result.reason || "MDBList didn't accept this key.", "bad");
    }
  } catch {
    setStatus(mdblistStatus, "Couldn't reach the server. Try again in a minute.", "bad");
  }
});

// ── Install ───────────────────────────────────────────────────────────────

const manifestField = $("#manifest-url");
const installNuvio = $("#install-nuvio");
const installStremio = $("#install-stremio");
const installError = $("#install-error");
const summary = $("#summary");
const dockSummary = $("#dock-summary");
const copyButton = $("#copy-link");

function problems() {
  if (core.rowCount(settings) === 0) return "Turn on at least one row.";
  if (settings.poster === "custom") {
    const problem = core.templateProblem(settings.template);
    if (problem) return `Poster link: ${problem}`;
  }
  return core.keyProblem("tmdb", settings.tmdbKey) || core.keyProblem("mdblist", settings.mdblistKey);
}

function renderInstall() {
  const rows = core.rowCount(settings);
  const countries = core.countrySummary(settings);
  const rowsText = `${rows} ${rows === 1 ? "row" : "rows"}`;
  summary.replaceChildren();
  if (rows) {
    const strong = document.createElement("strong");
    strong.textContent = rowsText;
    const extra = core.extraRows(settings);
    summary.append(strong, countries ? `: ${countries}${extra ? `, plus ${extra}` : ""}` : `: ${extra}`);
  } else {
    summary.textContent = "No rows on yet";
  }
  dockSummary.replaceChildren();
  const dockStrong = document.createElement("strong");
  dockStrong.textContent = rowsText;
  dockSummary.append(dockStrong, countries ? ` · ${countries}` : "");

  const problem = problems();
  installError.hidden = !problem;
  installError.textContent = problem || "";
  const manifest = core.manifestUrl(location.origin, settings);
  const links = core.appLinks(manifest);
  manifestField.value = problem ? "" : manifest;
  for (const [button, href] of [[installNuvio, links.nuvio], [installStremio, links.stremio]]) {
    button.href = problem ? "#install" : href;
    button.setAttribute("aria-disabled", String(Boolean(problem)));
  }
  copyButton.disabled = Boolean(problem);
  templateField.setAttribute("aria-invalid", String(settings.poster === "custom" && Boolean(core.templateProblem(settings.template)) && settings.template !== ""));
  templateError.hidden = !(settings.poster === "custom" && settings.template && core.templateProblem(settings.template));
  templateError.textContent = settings.poster === "custom" ? core.templateProblem(settings.template) || "" : "";
}

async function copyLink() {
  const value = manifestField.value;
  if (!value) return;
  let copied = true;
  try {
    await navigator.clipboard.writeText(value);
  } catch {
    if (doneDialog.open) doneDialog.close();  // the field can't be selected behind the pop-up
    manifestField.select();
    copied = Boolean(document.execCommand?.("copy"));
  }
  if (!copied) {
    manifestField.focus();
    manifestField.select();
    return toast("Your browser blocked copying. The link is selected, so copy it yourself.");
  }
  swapLabel(copyButton, "Copied");
  const hasKeys = settings.tmdbKey.trim() || settings.mdblistKey.trim();
  showDone("Link copied", [
    "Paste it where your app adds addons. If you installed this addon before, remove the old copy.",
    hasKeys ? "The link contains your keys, so keep it to yourself." : "",
  ], false);
}
copyButton.addEventListener("click", copyLink);

// ── Save ──────────────────────────────────────────────────────────────────
// Saved options live in this browser only. An installed addon keeps the settings in its own link.

const saveButtons = document.querySelectorAll(".save");
const saveStatus = $("#save-status");

function renderSaved() {
  const saved = readSaved();
  const isSaved = saved !== "" && saved === core.savedToken(settings);
  const blocked = Boolean(problems());
  for (const button of saveButtons) {
    button.classList.toggle("is-saved", isSaved && !blocked);
    button.disabled = blocked;
    $(".save-label", button).textContent = isSaved && !blocked ? "Saved" : "Save";
  }
  const text = blocked ? "" : isSaved ? "Your options are saved in this browser." : saved ? "You have unsaved changes." : "Not saved yet.";
  if (saveStatus.textContent !== text) saveStatus.textContent = text;
}

for (const button of saveButtons) {
  button.addEventListener("click", () => {
    try {
      localStorage.setItem("drama-settings", core.savedToken(settings));
    } catch {
      return toast("Your browser doesn't allow saving here. Copy the install link instead.");
    }
    renderSaved();
    const hasKeys = settings.tmdbKey.trim() || settings.mdblistKey.trim();
    showDone("Options saved", [
      "They'll be here when you come back in this browser. To use them in your app, install the addon with the new link and remove the old copy.",
      hasKeys ? "Your keys aren't saved here. They're only in your install link." : "",
    ], true);
  });
}

// ── The "done" pop-up ─────────────────────────────────────────────────────

const doneDialog = $("#done");

function showDone(title, lines, offerCopy) {
  $("#done-title").textContent = title;
  $("#done-rows").textContent = summary.textContent;
  $("#done-text").replaceChildren(...lines.filter(Boolean).map((line) => {
    const p = document.createElement("p");
    p.textContent = line;
    return p;
  }));
  $("#done-copy").hidden = !offerCopy;
  if (!doneDialog.open) doneDialog.showModal();
  $("#done-close").focus();
}

$("#done-close").addEventListener("click", () => doneDialog.close());
$("#done-copy").addEventListener("click", copyLink);
doneDialog.addEventListener("click", (event) => {
  if (event.target === doneDialog) doneDialog.close();  // the backdrop
});

function swapLabel(button, text) {
  const label = $(".copy-label", button);
  const original = "Copy link";
  button.classList.add("is-switching");
  setTimeout(() => {
    label.textContent = text;
    button.classList.remove("is-switching");
  }, 120);
  clearTimeout(button._reset);
  button._reset = setTimeout(() => {
    button.classList.add("is-switching");
    setTimeout(() => {
      label.textContent = original;
      button.classList.remove("is-switching");
    }, 120);
  }, 1800);
}

// The dock gives a way to the install buttons, and gets out of the way once they're on screen.
const dock = $("#dock");
new IntersectionObserver(([entry]) => dock.classList.toggle("is-hidden", entry.isIntersecting), {
  threshold: 0.2,
}).observe($("#install"));

// ── Toast ─────────────────────────────────────────────────────────────────

const toastElement = $("#toast");
let toastTimer = 0;
function toast(text) {
  toastElement.textContent = text;
  toastElement.classList.add("is-shown");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toastElement.classList.remove("is-shown"), 3200);
}

// ── Start ─────────────────────────────────────────────────────────────────

function changed() {
  renderInstall();
  renderSaved();
  renderPreview();
}

renderCountries();
changed();
loadSamples();
