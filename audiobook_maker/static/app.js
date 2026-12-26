"use strict";

const $ = (id) => document.getElementById(id);
const SPEEDS = [0.8, 0.9, 1, 1.1, 1.2, 1.3, 1.5];
const ACCENTS = { af: "American, female", am: "American, male", bf: "British, female", bm: "British, male" };

let book = null;      // the open book
let current = 0;      // the open chapter
let job = null;
let sample = null;    // the sample that is playing

// Server

async function api(method, path, body) {
  const options = { method };
  if (body instanceof FormData) options.body = body;
  else if (body !== undefined) {
    options.body = JSON.stringify(body);
    options.headers = { "Content-Type": "application/json" };
  }
  let response;
  try {
    response = await fetch("/api" + path, options);
  } catch {
    throw new Error("The app is not running. Start it again from the terminal.");
  }
  if (!response.ok) throw new Error((await response.json().catch(() => ({}))).error || "Something went wrong.");
  if (response.status === 204) return null;
  return response.headers.get("Content-Type").startsWith("audio") ? response.blob() : response.json();
}

let toastTimer;
function complain(error) {
  $("toast").textContent = error.message;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("toast").hidden = true), 7000);
}
const attempt = (action) => async (...args) => {
  try { return await action(...args); } catch (error) { complain(error); }
};

function ask(text, action) {
  const dialog = $("ask");
  const [no, yes] = dialog.querySelectorAll("button");
  $("ask-text").textContent = text;
  yes.textContent = action;
  dialog.showModal();
  return new Promise((resolve) => {
    no.onclick = () => dialog.close("no");
    yes.onclick = () => dialog.close("yes");
    dialog.onclose = () => { resolve(dialog.returnValue === "yes"); dialog.returnValue = ""; };
  });
}

// Small helpers

function element(tag, properties = {}, ...children) {
  const node = Object.assign(document.createElement(tag), properties);
  node.append(...children);
  return node;
}

function duration(minutes) {
  if (minutes < 1) return "under 1 min";
  const hours = Math.floor(minutes / 60);
  return hours ? `${hours} h ${minutes % 60} min` : `${minutes} min`;
}

function clock(seconds) {
  const s = Math.floor(seconds || 0);
  const pad = (n) => String(n).padStart(2, "0");
  return (s >= 3600 ? `${Math.floor(s / 3600)}:${pad(Math.floor(s / 60) % 60)}` : Math.floor(s / 60)) + ":" + pad(s % 60);
}

const working = (id) => job && ["starting", "reading", "writing"].includes(job.state) && (!id || job.book === id);

function fill(select, options, value) {
  select.replaceChildren(...options.map(([key, label]) => element("option", { value: key, textContent: label })));
  select.value = value;
}
const speeds = (value) => [...new Set([...SPEEDS, value])].sort((a, b) => a - b).map((s) => [s, `${s}×`]);

// Books

function status(b) {
  if (working(b.id)) return ["gold", "Being made"];
  if (job && job.book === b.id && job.state === "failed") return ["bad", "Failed"];
  if (b.audio) return b.changed ? ["warn", "Edited since"] : ["good", "Ready"];
  return ["none", "Not made yet"];
}

const showBooks = attempt(async () => {
  const books = await api("GET", "/books");
  $("empty").hidden = books.length > 0;
  $("list").hidden = !books.length;
  $("list").replaceChildren(...books.map((b) => {
    const [colour, label] = status(b);
    return element("li", {}, element("a", { href: `#/book/${b.id}` },
      b.cover ? element("img", { src: `/api/books/${b.id}/cover`, alt: "" }) : element("span", { className: "blank" }),
      element("div", {}, element("div", { className: "name", textContent: b.title }), element("div", { className: "muted", textContent: b.author })),
      element("span", { className: "muted", textContent: duration(b.minutes) }),
      element("span", { className: `status ${colour}`, textContent: label })));
  }));
});

const addBooks = attempt(async (files) => {
  let added;
  $("add").disabled = true;
  $("add").textContent = "Adding…";
  try {
    for (const file of files) {
      const form = new FormData();
      form.append("book", file);
      added = await api("POST", "/books", form);
    }
  } finally {
    $("add").disabled = false;
    $("add").textContent = "Add book";
    if (files.length === 1 && added) location.hash = `#/book/${added.id}`;
    else route();
  }
});

// Saving: text is saved shortly after typing stops, and before anything that depends on it.

let pending = null;
let timer;

function later(save) {
  // Edits to another field must not be dropped, so finish the earlier one first.
  if (pending && pending.key !== save.key) flush();
  pending = save;
  $("saved").textContent = "Saving…";
  clearTimeout(timer);
  timer = setTimeout(flush, 600);
}

let saving = Promise.resolve();
function flush() {
  clearTimeout(timer);
  const save = pending;
  pending = null;
  if (save) {
    saving = saving.then(async () => {
      try {
        const updated = await api("PATCH", save.path, save.changes);
        if (book && updated.id === book.id) { book = updated; drawFacts(); drawChapters(); }
        if (!pending) $("saved").textContent = "Saved";
      } catch (error) {
        $("saved").textContent = "Not saved";
        complain(error);
      }
    });
  }
  return saving;
}
addEventListener("beforeunload", (event) => { if (pending) { flush(); event.preventDefault(); } });

const chapterPath = (number) => `/books/${book.id}/chapters/${number}`;
const change = attempt(async (method, path, body) => {
  await flush();
  book = await api(method, path, body);
  drawBook();
});

// One book

const openBook = attempt(async (id) => {
  book = await api("GET", `/books/${id}`);
  current = Math.max(0, book.chapters.findIndex((c) => c.include));
  $("saved").textContent = "";
  $("cover").hidden = !book.cover;
  if (book.cover) $("cover").src = `/api/books/${id}/cover`;
  $("title").value = book.title;
  $("author").value = book.author;
  drawBook();
  loadPlayer();
  await openChapter(current);
});

function drawBook() {
  $("voice").value = book.voice;
  fill($("speed"), speeds(book.speed), book.speed);
  drawFacts();
  drawChapters();
  drawJob();
}

function drawFacts() {
  const [colour, label] = status(book);
  $("facts").replaceChildren(`${book.words.toLocaleString("en")} words, about ${duration(book.minutes)}  `,
    element("span", { className: `status ${colour}`, textContent: label }));
  $("make").textContent = book.audio ? "Make again" : "Make audiobook";
}

function drawChapters() {
  const chosen = book.chapters.filter((c) => c.include).length;
  $("chosen").textContent = `${chosen} of ${book.chapters.length}`;
  $("all").checked = chosen === book.chapters.length;
  $("all").indeterminate = chosen > 0 && chosen < book.chapters.length;
  const scroll = $("chapters").scrollTop;
  $("chapters").replaceChildren(...book.chapters.map((c, number) => {
    const box = element("input", { type: "checkbox", checked: c.include, title: "Include in the audiobook" });
    box.setAttribute("aria-label", `Include ${c.title}`);
    box.onchange = () => change("PATCH", chapterPath(number), { include: box.checked });
    const name = element("button", { title: c.title, onclick: () => openChapter(number) },
      element("span", { textContent: c.title }), element("span", { className: "muted", textContent: c.words.toLocaleString("en") }));
    return element("li", { className: `${number === current ? "on" : ""} ${c.include ? "" : "off"}` }, box, name);
  }));
  $("chapters").scrollTop = scroll;
}

const openChapter = attempt(async (number) => {
  await flush();
  const id = book.id;
  const chapter = await api("GET", chapterPath(number));
  if (!book || book.id !== id) return;
  current = number;
  $("chapter-title").value = chapter.title;
  $("text").value = chapter.text;
  $("text").scrollTop = 0;
  $("text").setSelectionRange(0, 0);
  $("saved").textContent = "";
  drawChapters();
});

function editField(id, path, field) {
  $(id).oninput = () => {
    const value = $(id).value;
    if (field !== "text" && !value.trim()) return;
    const target = path();
    later({ key: target + field, path: target, changes: { [field]: value } });
  };
}

const listen = attempt(async () => {
  if (sample) { stopSample(); return; }
  const { value, selectionStart: start, selectionEnd: end } = $("text");
  const from = start === end ? value.lastIndexOf("\n", start - 1) + 1 : start;
  const text = value.slice(from, start === end ? undefined : end).slice(0, 700);
  const button = $("listen");
  button.disabled = true;
  button.textContent = "Preparing…";
  try {
    await flush();
    const sound = await api("POST", `/books/${book.id}/sample`, { text });
    sample = new Audio(URL.createObjectURL(sound));
    sample.onended = stopSample;
    $("audio").pause();
    await sample.play();
    button.textContent = "Stop listening";
  } catch (error) {
    stopSample();
    throw error;
  } finally {
    button.disabled = false;
  }
});

function stopSample() {
  if (sample) { sample.pause(); URL.revokeObjectURL(sample.src); }
  sample = null;
  $("listen").textContent = "Listen";
}

// Progress

function drawJob() {
  const mine = working(book.id);
  $("job").hidden = !mine;
  $("make").disabled = Boolean(working());
  $("make").title = working() && !mine ? "Another audiobook is being made" : "";
  if (!mine) return;
  const share = job.total ? job.done / job.total : 0;
  const left = job.seconds_left === null ? "" : job.seconds_left < 60 ? ", under a minute left" : `, about ${duration(Math.round(job.seconds_left / 60))} left`;
  $("job-text").textContent = {
    starting: "Starting the voice…",
    reading: `Reading ${job.chapter}${left}`,
    writing: `Writing the audiobook, chapter ${Math.min(job.done + 1, job.total)} of ${job.total}`,
  }[job.state];
  if (job.state === "starting") $("job-bar").removeAttribute("value");
  else $("job-bar").value = share;
}

let engine = {};
async function poll() {
  try {
    const before = job && { ...job };
    const state = await api("GET", "/state");
    job = state.job;
    if (state.engine.notice && state.engine.notice !== engine.notice) complain(new Error(state.engine.notice));
    engine = state.engine;
    $("engine").textContent = engine.name ? `Now using the ${engine.name}` : "";
    const ended = before && job && before.state !== job.state && !working();
    if (ended && job.state === "failed") complain(new Error(`The audiobook could not be made: ${job.error}`));
    if (ended && book && book.id === job.book) {
      await flush();
      book = await api("GET", `/books/${book.id}`);
      drawBook();
      loadPlayer();
    } else if (book) drawJob();
    if (!$("books").hidden && before && job && before.state !== job.state) showBooks();
  } catch { /* the next action explains that the app is not running */ }
  setTimeout(poll, working() ? 700 : 3000);
}

// Player

function loadPlayer() {
  const audio = $("audio");
  audio.pause();
  $("player").hidden = !book.audio;
  if (!book.audio) { audio.removeAttribute("src"); return; }
  audio.src = `/api/books/${book.id}/audio?${Date.now()}`;
  $("download").href = `/api/books/${book.id}/audio?download`;
  $("player").title = `Saved as ${book.audio}`;
}

function drawPlayer() {
  const audio = $("audio");
  $("play").classList.toggle("on", !audio.paused);
  $("play").setAttribute("aria-label", audio.paused ? "Play" : "Pause");
  $("seek").max = audio.duration || 0;
  $("seek").value = audio.currentTime;
  $("now").textContent = clock(audio.currentTime);
  $("length").textContent = clock(audio.duration);
}

// Settings

const showSettings = attempt(async () => {
  const settings = await api("GET", "/settings");
  const form = document.forms[0];
  fill(form.elements.speed, speeds(settings.speed), settings.speed);
  for (const [name, value] of Object.entries(settings)) {
    const field = form.elements[name];
    if (field.type === "checkbox") field.checked = value; else field.value = value;
  }
  $("folder-error").textContent = "";
});

async function saveSetting({ target }) {
  const value = target.type === "checkbox" ? target.checked : target.name === "speed" ? Number(target.value) : target.value;
  try {
    await api("PATCH", "/settings", { [target.name]: value });
    $("folder-error").textContent = "";
  } catch (error) {
    if (target.name === "output_folder") $("folder-error").textContent = error.message; else complain(error);
  }
}

// Pages

async function route() {
  await flush();
  stopSample();
  $("audio").pause();
  book = null;
  const [, page, id] = location.hash.split("/");
  const name = page === "book" ? "book" : page === "settings" ? "settings" : "books";
  for (const main of document.querySelectorAll("main")) main.hidden = main.id !== name;
  for (const tab of document.querySelectorAll(".tabs a")) tab.classList.toggle("on", (tab.dataset.tab === "settings") === (name === "settings"));
  scrollTo(0, 0);
  if (name === "book") await openBook(id);
  else if (name === "settings") await showSettings();
  else await showBooks();
}

async function start() {
  const voices = (await api("GET", "/voices")).map((v) => {
    const name = v.slice(3);
    return [v, `${name[0].toUpperCase()}${name.slice(1)} (${ACCENTS[v.slice(0, 2)]})`];
  });
  fill($("voice"), voices);
  fill(document.forms[0].elements.voice, voices);

  $("add").onclick = () => $("file").click();
  $("file").onchange = () => { addBooks([...$("file").files]); $("file").value = ""; };
  $("voice").onchange = () => change("PATCH", `/books/${book.id}`, { voice: $("voice").value });
  $("speed").onchange = () => change("PATCH", `/books/${book.id}`, { speed: Number($("speed").value) });
  editField("title", () => `/books/${book.id}`, "title");
  editField("author", () => `/books/${book.id}`, "author");
  editField("chapter-title", () => chapterPath(current), "title");
  editField("text", () => chapterPath(current), "text");
  $("all").onchange = () => change("PATCH", `/books/${book.id}/chapters`, { include: $("all").checked });
  $("listen").onclick = listen;
  $("restore").onclick = async () => {
    if (!(await ask("Bring back the original text of this chapter? Your edits to it are lost.", "Restore"))) return;
    await change("POST", `${chapterPath(current)}/restore`);
    await openChapter(current);
  };
  $("remove").onclick = attempt(async () => {
    if (!(await ask("Remove this book and your text edits from the library? A finished audiobook file is kept.", "Remove"))) return;
    await flush();
    await api("DELETE", `/books/${book.id}`);
    location.hash = "#/";
  });
  $("make").onclick = attempt(async () => {
    await flush();
    await api("POST", `/books/${book.id}/make`);
    job = (await api("GET", "/state")).job;
    drawBook();
  });
  $("stop").onclick = attempt(async () => {
    $("job-text").textContent = "Stopping…";
    await api("POST", "/stop");
  });

  const audio = $("audio");
  $("play").onclick = () => { stopSample(); audio.paused ? audio.play().catch(complain) : audio.pause(); };
  $("seek").oninput = () => (audio.currentTime = $("seek").value);
  for (const name of ["play", "pause", "timeupdate", "loadedmetadata", "ended", "emptied"]) audio.addEventListener(name, drawPlayer);

  document.forms[0].onchange = saveSetting;
  document.forms[0].onsubmit = (event) => event.preventDefault();

  let depth = 0;
  const files = (event) => event.dataTransfer?.types.includes("Files");
  addEventListener("dragenter", (event) => { if (files(event)) { depth++; $("drop").hidden = false; } });
  addEventListener("dragleave", (event) => { if (files(event) && --depth <= 0) { depth = 0; $("drop").hidden = true; } });
  addEventListener("dragover", (event) => { if (files(event)) event.preventDefault(); });
  addEventListener("drop", (event) => {
    if (!files(event)) return;
    event.preventDefault();
    depth = 0;
    $("drop").hidden = true;
    addBooks([...event.dataTransfer.files]);
  });

  addEventListener("hashchange", route);
  await route();
  poll();
}

start().catch(complain);
