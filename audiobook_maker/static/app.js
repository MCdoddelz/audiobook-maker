"use strict";

const $ = (id) => document.getElementById(id);
const SPEEDS = [0.8, 0.9, 1, 1.1, 1.2, 1.3, 1.5];

let book = null;      // the open book
let current = 0;      // the open chapter
let job = null;
let sample = null;    // the sample that is playing
let here = false;      // whether this page asked for the sample that is being prepared
let preparing = false; // whether a sample is being prepared, here or in another tab
let voices = [];      // groups of voices: Qwen and Kokoro, female and male
let chapter = null;   // the open chapter as the speakers view shows it
let part = "text";    // the open part of the book page: text, cast, words, details or mistakes
let ticked = new Set();  // the ids of the characters that are ticked
let describing = null; // the character whose own voice is being made on the page
let queue = [];       // the books that wait to be made
let speakersShown = false;
let listenFrom = 0;   // where Listen starts in the speakers view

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
    throw new Error("The app is not running. Start it again.");
  }
  if (!response.ok) throw new Error((await response.json().catch(() => ({}))).error || "Something went wrong.");
  if (response.status === 204) return null;
  return response.headers.get("Content-Type").startsWith("audio") ? response.blob() : response.json();
}

let toastTimer;
const complain = (error) => {
  if (error.name !== "AbortError") tell(error.message, true);  // the browser says that when a sound is stopped before it starts
};
function tell(text, bad = false) {
  $("toast").textContent = text;
  $("toast").classList.toggle("problem", bad);
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("toast").hidden = true), 7000);
}
const attempt = (action) => async (...args) => {
  try { return await action(...args); } catch (error) { complain(error); }
};

// Resolves to false, or to { extra } with whether the extra choice was ticked.
function ask(text, action, extra = "") {
  const dialog = $("ask");
  const [no, yes] = dialog.querySelectorAll("button");
  $("ask-text").textContent = text;
  $("ask-extra").hidden = !extra;
  $("ask-extra").lastChild.textContent = extra;
  const box = $("ask-extra").firstChild;
  box.checked = false;
  yes.textContent = action;
  dialog.showModal();
  return new Promise((resolve) => {
    no.onclick = () => dialog.close("no");
    yes.onclick = () => dialog.close("yes");
    dialog.onclose = () => { resolve(dialog.returnValue === "yes" && { extra: box.checked }); dialog.returnValue = ""; };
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

const working = (id) => job && ["starting", "reading", "checking", "repairing", "writing", "people", "loading", "speakers", "describing", "designing", "fitting", "testing"].includes(job.state) && (!id || job.book === id);

function fill(select, options, value) {
  const one = ([key, label]) => element("option", { value: key, textContent: label });
  select.replaceChildren(...options.map((o) => (o.group ? element("optgroup", { label: o.group }, ...o.options.map(one)) : one(o))));
  select.value = value;
}

const ownLabel = (v) => `${v.name} (Own${v.note ? `, ${v.note}` : ""})`;
const ownOptions = (own) => own.map((v) => [v.voice, ownLabel(v)]);

// Voices for a menu. A menu for a man or a woman starts with the voices that fit.
function voiceMenu(gender, own = []) {
  const mine = own.length ? [{ name: "Your own voices", voices: ownOptions(own) }] : [];
  const fits = voices.filter((group) => group.gender === gender);
  return [...mine, ...fits, ...voices.filter((group) => group.gender !== gender)].map((group) => ({ group: group.name, options: group.voices }));
}
const speeds = (value) => [...new Set([...SPEEDS, value])].sort((a, b) => a - b).map((s) => [s, `${s}×`]);

// Books

function status(b) {
  if (working(b.id)) {
    const share = progress();
    const doing = { people: "Finding characters", speakers: "Finding speakers", fitting: "Choosing voices", describing: "Describing voices", designing: "Making voices" }[job.state]
      || { audiobook: "Being made", cast: "Finding characters", fit: "Choosing voices" }[job.kind] || "Making voices";
    return ["gold", share === null ? doing : `${doing}, ${Math.min(99, Math.floor(share * 100))}%`];
  }
  const place = queue.indexOf(b.id);
  if (place >= 0) return ["gold", place ? `Waiting, number ${place + 1}` : "Waiting, next"];
  if (b.problem && !b.audio) return ["bad", "Failed"];
  if (b.making) return ["warn", b.done === undefined ? "Paused" : `Paused, ${Math.floor(b.done * 100)}% saved`];
  if (b.audio) return b.changed ? ["warn", "Edited since"] : ["good", "Ready"];
  return ["none", "Not made yet"];
}

const inSeries = (b) => (b.series && b.number ? `${b.series}, book ${b.number}` : b.series);

async function removeBook(b) {
  const answer = await ask(`Remove “${b.title}” and your changes to it from the library? Voices you made for it are deleted too, except favorites.`, "Remove",
    b.audio ? "Also delete the finished audiobook from your computer" : "");
  if (!answer) return false;
  await flush();
  letGo();
  await api("DELETE", `/books/${b.id}${answer.extra ? "?audio=1" : ""}`);
  return true;
}

const showBooks = attempt(async () => {
  const [books, state] = [await api("GET", "/books"), await api("GET", "/state")];
  queue = state.queue;
  job = state.job;
  drawQueue(books);
  $("empty").hidden = books.length > 0;
  $("list").hidden = !books.length;
  $("list").replaceChildren(...books.map((b) => {
    const [colour, label] = status(b);
    const remove = element("button", { className: "quiet", textContent: "Remove", onclick: attempt(async () => { if (await removeBook(b)) await showBooks(); }) });
    remove.setAttribute("aria-label", `Remove ${b.title}`);
    const waits = queue.includes(b.id);
    const line = element("button", { className: "line", textContent: waits ? "Leave queue" : b.making && !working() ? "Continue" : "Add to queue" });
    line.style.visibility = working(b.id) ? "hidden" : "";
    line.title = waits ? "" : "Makes this audiobook when the ones before it are ready";
    line.onclick = attempt(async () => {
      await (waits ? api("DELETE", `/queue/${b.id}`) : api("POST", `/books/${b.id}/make`));
      await showBooks();
    });
    return element("li", {}, element("a", { href: `#/book/${b.id}` },
      b.cover ? element("img", { src: `/api/books/${b.id}/cover?${b.cover}`, alt: "" }) : element("span", { className: "blank" }),
      element("div", {}, element("div", { className: "name", textContent: b.title }), element("div", { className: "muted", textContent: [b.author, inSeries(b)].filter(Boolean).join("  ·  ") })),
      element("span", { className: "muted", textContent: duration(b.minutes) }),
      element("span", { className: `status ${colour}`, textContent: label })), line, remove);
  }));
  $("list").books = books;
});

function drawQueue(books) {
  const title = (id) => `“${(books.find((b) => b.id === id) || {}).title}”`;
  const making = working() && job.kind === "audiobook";
  $("queue").hidden = !queue.length;
  $("queue-start").hidden = Boolean(working());
  $("queue-text").textContent = `${queue.length} ${queue.length === 1 ? "book is" : "books are"} waiting. `
    + (making ? `Now making ${title(job.book)}.` : working() ? "They start when the current task is ready." : `${title(queue[0])} is next.`);
}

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
        if (book && updated.id === book.id) { book = updated; drawFacts(); drawChapters(); loadEstimate(); }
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
  const { id } = book;
  await flush();
  showAgain(id, await api(method, path, body));
});

// Draw the book with its changes, unless another page was opened in the meantime.
function showAgain(id, changed) {
  if (!book || book.id !== id) return false;
  book = changed;
  drawBook();
  return true;
}

// One book

async function openBook(id) {
  let opened;
  try {
    opened = await api("GET", `/books/${encodeURIComponent(id || "-")}`);
  } catch (error) {
    location.replace("#/");  // removed, or a wrong address
    throw error;
  }
  if (location.hash.split("/")[2] !== id) return;  // another page was opened in the meantime
  book = opened;
  $("book").hidden = false;
  describing = null;
  ticked.clear();
  current = Math.max(0, book.chapters.findIndex((c) => c.include));
  $("saved").textContent = "";
  for (const field of ["title", "author", "series", "number", "narrator"]) $(field).value = book[field];
  drawBook();
  loadPlayer();
  await openChapter(current);
}

function drawBook() {
  fill($("voice"), voiceMenu("", book.own_voices), book.voice);
  fill($("speed"), speeds(book.speed), book.speed);
  drawFacts();
  drawChapters();
  drawCast();
  drawWords();
  drawMistakes();
  drawDetails();
  drawPart();
  drawJob();
  loadEstimate();
}

// How long the audiobook takes to make, with the voices as they are and with one kind for everyone.
let estimate = null;
async function loadEstimate() {
  const id = book.id, asked = {};
  loadEstimate.last = asked;
  if (estimate?.id !== id) estimate = null;
  if (working(id)) { drawEstimate(); return; }
  try {
    const found = await api("GET", `/books/${id}/estimate`);
    if (loadEstimate.last !== asked || !book || book.id !== id) return;
    estimate = { id, ...found };
    drawEstimate();
    drawJob();
  } catch { /* the estimate is only extra information */ }
}

const about = (seconds) => (seconds < 60 ? "under 1 min" : `about ${duration(Math.round(seconds / 60))}`);

function drawEstimate() {
  $("estimate").hidden = !estimate || Boolean(working(book.id));
  if ($("estimate").hidden) return;
  const parts = [`${book.making ? "Left to make" : "Time to make"}: ${about(estimate.seconds)}`];
  if (estimate.qwen_works) parts.push(`all Qwen: ${about(estimate.qwen)}`);
  parts.push(`all Kokoro: ${about(estimate.kokoro)}`);
  $("estimate").textContent = estimate.qwen_used && !estimate.qwen_works
    ? "The Qwen voices need the graphics card, which is turned off in Settings." : parts.join("  ·  ");
}

function drawPart() {
  if (part === "mistakes" && !book.mistakes.length) part = "text";
  for (const tab of document.querySelectorAll("[data-part]")) tab.classList.toggle("on", tab.dataset.part === part);
  $("work").hidden = part !== "text";
  for (const name of ["cast", "words", "details", "mistakes"]) $(name).hidden = part !== name;
  $("mistakes-tab").hidden = !book.mistakes.length;
  $("mistakes-tab").textContent = `Mistakes (${book.mistakes.length})`;
  $("view").hidden = !book.cast.length;
  if (!book.cast.length) speakersShown = false;
  $("view").textContent = speakersShown ? "Edit text" : "Show speakers";
  $("text").hidden = speakersShown;
  $("reader").hidden = !speakersShown;
}

function drawFacts() {
  const [colour, label] = status(book);
  $("facts").replaceChildren(`${book.words.toLocaleString("en")} words, about ${duration(book.minutes)}  `,
    element("span", { className: `status ${colour}`, textContent: label }));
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
    const line = element("li", { className: `${number === current ? "on" : ""} ${c.include ? "" : "off"}`, draggable: true }, box, name);
    line.ondragstart = (event) => {
      dragged = number;
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", c.title);
    };
    line.ondragend = () => { dragged = null; showGap(null); };
    line.ondragover = (event) => {
      if (dragged === null) return;
      event.preventDefault();
      showGap(line, isBelow(line, event));
    };
    line.ondrop = (event) => {
      if (dragged === null) return;
      event.preventDefault();
      const gap = number + (isBelow(line, event) ? 1 : 0);
      const from = dragged, to = gap > from ? gap - 1 : gap;
      dragged = null;
      if (to !== from) moveChapter(from, to);
    };
    return line;
  }));
  $("chapters").scrollTop = scroll;
}

let dragged = null;  // the number of the chapter that is being dragged
const isBelow = (line, event) => { const { top, height } = line.getBoundingClientRect(); return event.clientY > top + height / 2; };
function showGap(line, below) {
  for (const other of $("chapters").children) {
    other.classList.toggle("above", other === line && !below);
    other.classList.toggle("below", other === line && below);
  }
}

// Change the order of the chapters. next is the chapter to show afterwards.
const reorder = attempt(async (number, action, body, next) => {
  const { id } = book;
  await flush();
  const changed = await api("POST", `/books/${id}/chapters/${number}/${action}`, body);
  if (!book || book.id !== id) return;
  current = next;
  showAgain(id, changed);
  await openChapter(next);
  $("chapters").children[next]?.scrollIntoView({ block: "nearest" });
});

function moveChapter(from, to) {
  const shown = current === from ? to : current - (from < current) + (to <= current - (from < current));
  return reorder(from, "move", { to }, shown);
}

const moreForChapter = attempt(async (action) => {
  const last = book.chapters.length - 1, title = book.chapters[current].title;
  if (action === "up" && current > 0) await moveChapter(current, current - 1);
  if (action === "down" && current < last) await moveChapter(current, current + 1);
  if (action === "split") await reorder(current, "split", { at: speakersShown ? listenFrom : wholeLetters($("text").value.slice(0, $("text").selectionStart)) }, current + 1);
  if (action === "join" && current < last
    && await ask(`Join “${title}” with “${book.chapters[current + 1].title}”? They become one chapter with the first title.`, "Join")) await reorder(current, "join", {}, current);
  if (action === "restore" && await ask("Bring back the original text of this chapter? Your edits to it are lost.", "Restore")) {
    await change("POST", `${chapterPath(current)}/restore`);
    await openChapter(current);
  }
});

// The app counts whole characters, while the browser counts some of them double.
const wholeLetters = (text) => [...text].length;

const openChapter = attempt(async (number) => {
  await flush();
  const id = book.id;
  const opened = await api("GET", chapterPath(number));
  if (!book || book.id !== id) return;
  chapter = opened;
  current = number;
  listenFrom = 0;
  drawReader();
  $("reader").scrollTop = 0;
  $("chapter-title").value = chapter.title;
  $("text").value = chapter.text;
  $("text").scrollTop = 0;
  $("text").setSelectionRange(0, 0);
  $("saved").textContent = "";
  drawChapters();
});

function editField(id, path, field, needed = true) {
  $(id).oninput = () => {
    const value = $(id).value;
    if (needed && !value.trim()) return;
    const target = path();
    later({ key: target + field, path: target, changes: { [field]: value } });
  };
}

const listen = attempt(async () => {
  if (sample) { stopSample(); return; }
  const { value, selectionStart: start, selectionEnd: end } = $("text");
  const from = start === end ? value.lastIndexOf("\n", start - 1) + 1 : start;
  const count = wholeLetters;
  const wanted = speakersShown
    ? { chapter: current, start: listenFrom, end: count(chapter.text) }
    : { chapter: current, start: count(value.slice(0, from)), end: count(start === end ? value : value.slice(0, end)) };
  await play($("listen"), wanted);
});

async function play(button, wanted, get = () => api("POST", `/books/${book.id}/sample`, wanted)) {
  stopSample();
  const label = button.textContent;
  here = preparing = true;
  drawOnce();
  button.textContent = "Preparing…";
  try {
    await flush();
    const sound = await get();
    sample = new Audio(URL.createObjectURL(sound));
    sample.reset = () => (button.textContent = label);
    sample.onended = stopSample;
    sample.button = button;
    $("audio").pause();
    await sample.play();
    button.textContent = button === $("listen") ? "Stop listening" : "Stop";
  } catch (error) {
    stopSample();
    button.textContent = label;
    throw error;
  } finally {
    here = preparing = false;
    drawOnce();
  }
}

// The app prepares one voice at a time, and does one task at a time. What a button needs is in data-one:
// "clip" plays what is there already, "voice" lets a voice read something, and "task" starts a longer task.
function blocked(needs) {
  if (preparing) return true;
  if (needs === "clip" || !working()) return false;
  return needs === "task" || job.kind !== "audiobook" || ["loading", "checking"].includes(job.state);
}

function once(needs, button, off = () => false) {
  button.dataset.one = needs;
  button.off = off;
  button.disabled = blocked(needs) || off();
  return button;
}

function drawOnce() {
  for (const button of document.querySelectorAll("[data-one]")) {
    button.disabled = sample?.button !== button && (blocked(button.dataset.one) || Boolean(button.off?.()));
  }
}

function stopSample() {
  if (sample) { sample.pause(); URL.revokeObjectURL(sample.src); sample.reset(); }
  sample = null;
  drawOnce();
}

// Characters

const castPath = (person) => `/books/${book.id}/cast/${person.id}`;
const lineCount = (n) => (n === 1 ? "1 line" : n ? `${n.toLocaleString("en")} lines` : "");
const GENDERS = [["female", "Female"], ["male", "Male"], ["unknown", "Unknown"]];

function select(options, value, label, action) {
  const node = element("select");
  fill(node, options, value);
  node.setAttribute("aria-label", label);
  node.onchange = () => action(node.value);
  return node;
}

function listenButton(voice, who) {
  const button = element("button", { textContent: "Listen" });
  button.onclick = attempt(() => (button.textContent === "Stop" ? stopSample() : play(button, { voice, who })));
  return once("voice", button);
}

function drawCast() {
  const lines = (test) => book.cast.filter(test).reduce((sum, p) => sum + p.lines, 0);
  const minor = (gender) => (p) => !p.main && p.gender === gender;
  $("cast-facts").textContent = !book.cast.length
    ? "Give each main character a voice. A local AI model in Ollama can list the characters for you, or you can add them yourself."
    : book.unassigned ? `${lineCount(book.unassigned)} without a speaker, read by the narrator.` : "Every line has a speaker.";
  if (job && job.kind === "cast" && job.book === book.id && job.state === "done") {
    $("cast-facts").textContent += ` Found in ${job.seconds < 90 ? `${job.seconds} seconds` : `${Math.round(job.seconds / 60)} minutes`}${job.ollama ? `, with Ollama on the ${job.ollama}` : ""}.`;
  }
  const all = $("all-voices");
  all.value = "";
  all.querySelector("[value=series]").hidden = !book.series_books.length;
  all.onchange = attempt(async () => {
    const wanted = all.value;
    all.value = "";
    if (wanted === "fit") {
      if (await ask("Let Ollama choose the ready-made Qwen voice that fits each main character best? This replaces their voices, except the ones you made from a prompt.", "Choose voices")) await begin(`/books/${book.id}/cast/fit`);
      return;
    }
    if (wanted === "series") { await seriesVoices(); return; }
    if (wanted !== "own") { await change("POST", `/books/${book.id}/voices`, { kind: wanted }); return; }
    if (await ask("Give every main character a voice of their own? Ollama writes a prompt for each voice from the book, and Qwen makes it. You can change them afterwards.", "Make voices")) await begin(`/books/${book.id}/cast/voices`);
  });
  $("find").textContent = book.cast.length ? "Find again" : "Find characters";
  $("find").className = book.cast.length ? "" : "primary";

  const standard = (field, name, note, count) => element("li", { className: "standard" }, element("span"),
    element("div", {}, element("div", { className: "serif", textContent: name }), element("small", { textContent: note })),
    element("span", { className: "muted", textContent: count }), element("span"),
    select(voiceMenu(field, book.own_voices), book[field], `Voice of ${name}`, (value) => change("PATCH", `/books/${book.id}`, { [field]: value })),
    listenButton(book[field]), element("span"));

  $("people").replaceChildren(
    standard("voice", "Narrator", "Reads everything outside quotation marks", ""),
    standard("female", "Other women", "Standard female voice", lineCount(lines(minor("female")))),
    standard("male", "Other men", "Standard male voice", lineCount(lines(minor("male")))),
    ...book.cast.flatMap((person) => (person.id === describing ? [drawPerson(person), drawOwnVoice(person)] : [drawPerson(person)])));
  drawTicked();
}

// The characters that are ticked, to give them all a voice at once

const tickedPeople = () => book.cast.filter((p) => ticked.has(p.id));

function drawTicked() {
  const count = tickedPeople().length, all = $("all-people");
  $("choose-people").hidden = !book.cast.length;
  $("chosen-people").textContent = count ? `${count} of ${book.cast.length} chosen` : "Tick characters to give them all a voice at once";
  all.checked = count > 0 && count === book.cast.length;
  all.indeterminate = count > 0 && count < book.cast.length;
  for (const id of ["fit-chosen", "make-chosen"]) once("task", $(id), () => !book || !tickedPeople().length);
}

const voicesForTicked = (path, action, question) => attempt(async () => {
  const people = tickedPeople().map((p) => p.id);
  if (!(await ask(question(people.length === 1 ? tickedPeople()[0].name : `these ${people.length} characters`), action))) return;
  await begin(`/books/${book.id}/cast/${path}`, { people });
  ticked.clear();
  if (book) drawCast();
});

function drawPerson(person) {
  const name = element("input", { value: person.name, spellcheck: false });
  name.setAttribute("aria-label", "Name");
  name.onchange = () => (name.value.trim() ? change("PATCH", castPath(person), { name: name.value }) : (name.value = person.name));
  const standard = person.gender === "unknown" ? "Same as narrator" : `Standard ${person.gender} voice`;
  const own = person.gender === "unknown" ? [] : [["narrator", "Same as narrator"]];
  const chosen = !person.main ? "standard" : person.voice || (own.length ? "narrator" : "standard");
  const isFor = (v) => person.own.voices.includes(v.voice);
  const ready = ownOptions([...book.own_voices.filter(isFor), ...book.own_voices.filter((v) => !isFor(v))]);
  const choose = (value) => (value === "describe" ? openOwnVoice(person) : change("PATCH", castPath(person),
    value === "standard" ? { main: false, voice: null } : { main: true, voice: value === "narrator" ? null : value }));
  const others = book.cast.filter((p) => p !== person);
  const more = select([["", "More"], ["remove", "Remove"], ...others.map((p) => [p.id, `Same as ${p.name}`])], "", `More for ${person.name}`, async (value) => {
    more.value = "";
    if (value === "remove") {
      if (await ask(`Remove ${person.name}? Their lines are then read by the narrator.`, "Remove")) await changeCast("DELETE", castPath(person));
    } else {
      const other = others.find((p) => p.id === Number(value));
      if (await ask(`Join ${person.name} with ${other.name}? ${other.name} then says the lines of both.`, "Join")) await changeCast("DELETE", `${castPath(person)}?into=${value}`);
    }
  });
  const used = person.main ? person.voice || book.voice : book[person.gender] || book.voice;
  const tick = element("input", { type: "checkbox", checked: ticked.has(person.id) });
  tick.setAttribute("aria-label", `Choose ${person.name}`);
  tick.onchange = () => { if (tick.checked) ticked.add(person.id); else ticked.delete(person.id); drawTicked(); };
  return element("li", { className: person.main ? "" : "minor" }, tick,
    element("div", {}, name, element("small", { textContent: [person.storyteller ? "Tells the story" : "", ...person.aliases].filter(Boolean).join(", ") })),
    element("span", { className: "muted", textContent: lineCount(person.lines) }),
    select(GENDERS, person.gender, `Gender of ${person.name}`, (gender) => change("PATCH", castPath(person), { gender })),
    select([["standard", standard], ...own, { group: "Your own voices", options: [...ready, ["describe", "Describe a voice…"]] }, ...voiceMenu(person.gender)], chosen, `Voice of ${person.name}`, choose),
    listenButton(used, person.id), more);
}

// A voice made from a description

async function begin(path, body = {}) {
  await flush();
  await api("POST", path, body);
  job = (await api("GET", "/state")).job;
  if (book) drawBook();
}

const reloadBook = async () => { const { id } = book; showAgain(id, await api("GET", `/books/${id}`)); };

// A voice of your own, to rename, listen to, use, mark as favorite or delete.
function voiceRow(v, listen, use, reload) {
  const path = `/own-voices/${v.voice}`;
  const field = (name, label, placeholder) => {
    const input = element("input", { value: v[name], placeholder, spellcheck: false, maxLength: 60 });
    input.setAttribute("aria-label", label);
    input.onchange = attempt(async () => {
      if (name === "name" && !input.value.trim()) { input.value = v.name; return; }
      await api("PATCH", path, { [name]: input.value });
      v[name] = input.value.trim();
      for (const option of document.querySelectorAll(`option[value="${v.voice}"]`)) option.textContent = ownLabel(v);
    });
    return input;
  };
  const star = element("button", { className: "star", title: "Favorites can be used in every book" });
  const drawStar = () => {
    star.textContent = v.favorite ? "★" : "☆";
    star.classList.toggle("on", v.favorite);
    star.setAttribute("aria-pressed", v.favorite);
    star.setAttribute("aria-label", `Favorite ${v.name}`);
  };
  drawStar();
  star.onclick = attempt(async () => {
    await api("PATCH", path, { favorite: !v.favorite });
    v.favorite = !v.favorite;
    drawStar();
  });
  const remove = element("button", { className: "quiet", textContent: "Delete" });
  remove.onclick = attempt(async () => {
    if (!(await ask(`Delete the voice “${v.name}”? The same prompt will not give exactly the same voice again.`, "Delete"))) return;
    await api("DELETE", path);
    await reload();
  });
  return element("li", {}, field("name", "Name of the voice", "Name"), field("note", `Short description of ${v.name}`, "Short description"),
    star, listen, use, remove, element("small", { textContent: v.prompt, title: v.prompt }));
}

const showVoices = attempt(async () => {
  const own = await api("GET", "/own-voices");
  $("voice-list").hidden = !own.length;
  $("no-voices").hidden = own.length > 0;
  $("voice-list").replaceChildren(...own.map((v) => {
    const hear = element("button", { textContent: "Listen" });
    hear.onclick = attempt(() => (hear.textContent === "Stop" ? stopSample() : play(hear, null, () => api("GET", `/own-voices/${v.voice}/clip`))));
    return voiceRow(v, once("clip", hear), element("span", { className: "muted", textContent: v.title, title: `Made for ${v.title}` }), showVoices);
  }));
});

function openOwnVoice(person) {
  describing = person.id;
  drawCast();
}

function drawOwnVoice(person) {
  const text = element("textarea", { value: person.own.prompt, rows: 3, maxLength: 500, placeholder: "Write a prompt for the voice, such as: An old, tired wizard with a deep voice. Or press Add prompt, and Ollama writes one from the book." });
  text.setAttribute("aria-label", `Prompt for the voice of ${person.name}`);
  text.oninput = () => {
    drawOnce();
    later({ key: `${castPath(person)}prompt`, path: castPath(person), changes: { prompt: text.value } });
  };
  const write = element("button", { textContent: person.own.prompt ? "New prompt" : "Add prompt", title: "Ollama writes a prompt from what the book says about this character" });
  once("task", write);
  write.onclick = attempt(async () => {
    if (text.value.trim() && !(await ask("Replace this prompt with a new one from the book?", "Replace"))) return;
    await begin(`${castPath(person)}/describe`);
  });
  const make = element("button", { className: "primary", textContent: person.own.voices.length ? "Make another voice" : "Make voice" });
  once("task", make, () => !text.value.trim());
  make.onclick = attempt(() => begin(`${castPath(person)}/voice`, { prompt: text.value }));
  const close = element("button", { className: "quiet", textContent: "Close", onclick: () => { describing = null; drawCast(); } });
  const versions = book.own_voices.filter((v) => person.own.voices.includes(v.voice)).map((v) => {
    const used = person.main && person.voice === v.voice;
    const use = element("button", { textContent: used ? "In use" : "Use this voice", disabled: used });
    use.onclick = () => change("PATCH", castPath(person), { main: true, voice: v.voice });
    return voiceRow(v, listenButton(v.voice, person.id), use, reloadBook);
  });
  return element("li", { className: "own" }, text,
    element("div", { className: "row" }, element("small", { textContent: "Describe age, sex, accent, pitch and way of speaking. The same prompt gives a new voice each time." }), close, write, make),
    element("ul", { className: "own-voices" }, ...versions));
}

// Details

function drawDetails() {
  const picture = book.cover ? `/api/books/${book.id}/cover?${book.cover}` : "";
  for (const id of ["cover", "big-cover"]) {
    $(id).hidden = !picture;
    if (picture) $(id).src = picture;
  }
  $("no-cover").hidden = Boolean(picture);
  $("change-cover").textContent = picture ? "Change cover" : "Add cover";
  $("original-cover").hidden = !book.own_cover;
  $("same-series").hidden = !book.series_books.length;
  $("same-series").firstChild.textContent = `Also in this series: ${book.series_books.map((title) => `“${title}”`).join(", ")}.`;
}

async function changeCover(file) {
  const { id } = book, form = new FormData();
  form.append("cover", file);
  await flush();
  showAgain(id, await api("PUT", `/books/${id}/cover`, form));
}

const seriesVoices = attempt(async () => {
  const { id } = book;
  if (!(await ask(`Use the narrator and the character voices of “${book.series_books[0]}”${book.series_books.length > 1 ? " and the rest of the series" : ""} in this book? They replace the voices chosen here.`, "Use their voices"))) return;
  await flush();
  const changed = await api("POST", `/books/${id}/series-voices`);
  if (!showAgain(id, changed)) return;
  tell(changed.recognized ? `${changed.recognized} ${changed.recognized === 1 ? "character has" : "characters have"} the same voice as before.`
    : book.cast.length ? "The narrator has the same voice. No characters were recognized."
      : "The narrator has the same voice. Characters get theirs when you press Find characters.");
});

const loadSeries = attempt(async () => {
  const names = [...new Set((await api("GET", "/books")).map((b) => b.series).filter(Boolean))].sort();
  $("all-series").replaceChildren(...names.map((value) => element("option", { value })));
});

// Pronunciation

const saveWords = (words) => change("PUT", `/books/${book.id}/pronunciation`, words);

function drawWords(extra = null) {
  const words = [...book.pronunciation, ...(extra ? [extra] : [])];
  if (!words.length) { $("word-list").replaceChildren(); return; }
  $("word-list").replaceChildren(...words.map((entry, number) => {
    const word = element("input", { value: entry.word, placeholder: "Word in the book", spellcheck: false });
    const sound = element("input", { value: entry.sound, placeholder: "How it sounds", spellcheck: false });
    word.setAttribute("aria-label", "Word in the book");
    sound.setAttribute("aria-label", `How ${entry.word || "it"} sounds`);
    const save = (changes) => {
      const changed = { ...entry, word: word.value, sound: sound.value, ...changes };
      if (word.value.trim() && sound.value.trim()) saveWords(words.map((w, n) => (n === number ? changed : w)));
    };
    word.onchange = sound.onchange = () => save({});
    const where = select([["", "This book"], ["all", "All books"]], entry.everywhere ? "all" : "", "Where to use it", (value) => {
      entry.everywhere = Boolean(value);
      save({});
    });
    const button = element("button", { textContent: "Listen" });
    button.onclick = attempt(() => (button.textContent === "Stop" ? stopSample() : play(button, { word: word.value, sound: sound.value })));
    const remove = element("button", { className: "quiet", textContent: "Remove", onclick: () => saveWords(book.pronunciation.filter((w) => w !== entry)) });
    return element("li", {}, word, sound, where, once("voice", button), remove);
  }));
}

function addWord() {
  drawWords({ word: "", sound: "", everywhere: false });
  $("word-list").lastChild.querySelector("input").focus();
}

// Mistakes

function drawMistakes() {
  $("mistake-list").replaceChildren(...book.mistakes.map((mistake) => {
    const path = `/books/${book.id}/mistakes/${mistake.file}`;
    const hear = element("button", { textContent: "Listen" });
    hear.onclick = attempt(() => (hear.textContent === "Stop" ? stopSample() : play(hear, null, () => api("GET", path))));
    const again = element("button", { textContent: "Read again", hidden: !/^(qwen|own)_/.test(mistake.voice) });
    again.onclick = attempt(async () => {
      await play(again, null, () => api("POST", `/books/${book.id}/again`, { file: mistake.file }));
      again.textContent = "Read again";
    });
    const fine = element("button", { className: "quiet", textContent: "It is fine", onclick: () => change("DELETE", path) });
    return element("li", {}, element("div", {}, mistake.text,
      element("small", { className: "muted", textContent: `Heard: ${mistake.heard || "nothing"}` }),
      element("small", { className: "muted", textContent: mistake.chapter })), once("clip", hear), once("voice", again), fine);
  }));
}

const readAgain = attempt(async () => {
  const count = wholeLetters;
  const start = speakersShown ? listenFrom : count($("text").value.slice(0, $("text").selectionStart));
  await play($("again"), null, () => api("POST", `/books/${book.id}/again`, { chapter: current, start }));
  $("again").textContent = "Read again";
  await reloadBook();
});

// Removing or joining characters also changes who says the lines of the open chapter.
async function changeCast(method, path) {
  await change(method, path);
  await openChapter(current);
}

function speaker(who) {
  if (who === 0) return "Narrator";
  return book.cast.find((p) => p.id === who)?.name || "Unknown";
}

function drawReader() {
  if (!chapter || !book) return;
  let at = 0;
  const nodes = [];
  for (const [text, number] of chapter.parts) {
    const start = at;
    at += [...text].length;
    if (number === null) { nodes.push(text); continue; }
    const who = chapter.speakers[number];
    const quote = element("span", { role: "button", tabIndex: 0, className: `quote ${who === null ? "unknown" : ""}` },
      element("span", { className: "tag", textContent: speaker(who) }), text);
    quote.onclick = () => chooseSpeaker(quote, number, start);
    quote.onkeydown = (event) => { if (event.key === "Enter") quote.onclick(); };
    nodes.push(quote);
  }
  $("reader").replaceChildren(...nodes);
}

function chooseSpeaker(quote, number, start) {
  listenFrom = start;
  const choose = (who) => attempt(async () => {
    $("who").hidePopover();
    await api("PATCH", `${chapterPath(current)}/speakers`, { quote: number, who });
    chapter.speakers[number] = who;
    const scroll = $("reader").scrollTop;
    drawReader();
    $("reader").scrollTop = scroll;
    await reloadBook();
  });
  const options = [...book.cast.map((p) => [p.id, p.name]), [0, "Not speech, read by the narrator"], [null, "Unknown"]];
  $("who").replaceChildren(...options.map(([who, name]) =>
    element("button", { textContent: name, className: chapter.speakers[number] === who ? "on" : "", onclick: choose(who) })));
  $("who").showPopover();
  const place = quote.getClientRects()[0], menu = $("who").getBoundingClientRect();
  $("who").style.left = `${Math.max(8, Math.min(place.left, innerWidth - menu.width - 8))}px`;
  $("who").style.top = `${place.bottom + menu.height + 8 > innerHeight ? Math.max(8, place.top - menu.height - 4) : place.bottom + 4}px`;
}

const findCast = attempt(async () => {
  if (book.cast.length && !(await ask("Look for the characters again? Voices you chose are kept for the same names. Speakers you set by hand are replaced.", "Find again"))) return;
  await flush();
  await api("POST", `/books/${book.id}/cast/find`);
  ticked.clear();
  job = (await api("GET", "/state")).job;
  if (book) drawBook();
});

const addPerson = attempt(async () => {
  let number = 1;
  while (book.cast.some((p) => p.name === `Character ${number}`)) number++;
  await change("POST", `/books/${book.id}/cast`, { name: `Character ${number}` });
  const names = $("people").querySelectorAll("input:not([type])");
  names[names.length - 1].select();
});

// Progress

// From 0 to 1, or null when it is not known. The app guesses how far a long step is by how long it took before.
function progress() {
  if (["starting", "loading"].includes(job.state) || !job.total) return null;
  if (["describing", "designing", "fitting"].includes(job.state) && !job.done && job.partly === null) return null;
  return (job.before + job.done + (job.partly || 0)) / (job.before + job.total);
}

function drawJob() {
  const mine = working(book.id);
  const paused = book.making && !mine && !queue.includes(book.id);
  $("job").hidden = !mine && !paused;
  $("pause").hidden = Boolean(mine) && job.kind !== "audiobook";
  $("pause").textContent = paused ? "Resume" : "Pause";
  $("pause").disabled = Boolean(paused && working());
  $("make").hidden = Boolean(paused);  // Resume takes its place
  const waits = queue.includes(book.id);
  $("make").disabled = Boolean(mine);
  if (waits) $("make").textContent = "Leave queue";
  else if (working() && !mine) $("make").textContent = "Add to queue";
  else $("make").textContent = book.audio ? "Make again" : "Make audiobook";
  $("again").hidden = !(estimate?.id === book.id && estimate.qwen_used);
  drawOnce();
  if (paused) {
    const known = estimate?.id === book.id ? estimate : null;
    const failed = book.problem ? `Stopped by a problem: ${book.problem} ` : "Paused";
    $("job-text").textContent = failed + (known ? `, ${Math.floor(known.done * 100)}% read, ${about(known.seconds)} left` : "");
    $("job-bar").value = known ? known.done : 0;
  }
  if (!mine) return;
  drawFacts();
  if (job.state === "writing") letGo();
  const share = progress();
  const percent = share === null ? "" : `, ${Math.min(99, Math.floor(share * 100))}%`;
  const left = job.seconds_left === null ? "" : job.seconds_left < 60 ? ", under a minute left" : `, about ${duration(Math.round(job.seconds_left / 60))} left`;
  const place = job.device ? ` on the ${job.device}` : "";
  const slow = job.trouble ? `. This is slow, because the graphics card could not be used: ${job.trouble}` : "";
  $("job-text").textContent = {
    checking: `Listening for mistakes${percent}${left}`,
    repairing: `Reading ${job.total} ${job.total === 1 ? "sentence" : "sentences"} with a mistake again${percent}${left}`,
    fitting: `Choosing a voice for ${job.chapter}${job.total > 1 ? `, ${job.done + 1} of ${job.total}` : ""}${percent}${left}`,
    describing: `Writing a prompt for the voice of ${job.chapter}${job.total > 1 ? `, ${job.done + 1} of ${job.total}` : ""}${percent}${left}`,
    designing: `Making ${job.total > 1 ? `${job.total} voices` : "the voice"}${percent}${left}${percent ? "" : ". The first time, this downloads 4.5 GB…"}`,
    starting: job.kind === "cast" ? "Starting Ollama…" : job.qwen ? "Starting the voices. The first time, Qwen downloads 4.5 GB…" : "Starting the voice…",
    people: `Reading the book to find the characters${place}${percent}${left}`,
    loading: `Loading the model that ${job.kind === "cast" ? "finds the speakers" : "listens for mistakes"}. The first time, it downloads 1.6 GB…`,
    speakers: `Finding out who says each line${place}${percent}${left}${slow}`,
    reading: `Reading ${job.chapter}${percent}${left}`,
    writing: `Writing the audiobook, chapter ${Math.min(job.done + 1, job.total)} of ${job.total}`,
  }[job.state];
  if (ending === job.kind) $("job-text").textContent = "Stopping…";
  else if (ending === "pause") $("job-text").textContent = "Finishing the current sentences, then pausing…";
  if (share === null) $("job-bar").removeAttribute("value");
  else $("job-bar").value = share;
}

// Messages when an audiobook is ready, and turning off the computer

let told = null;  // the number of the last audiobook there was a message about
let notify = false;
function tellEnded(ended) {
  const last = Math.max(0, ...ended.map((one) => one.id));
  if (told !== null && notify && window.Notification?.permission === "granted") {
    for (const one of ended.filter(({ id }) => id > told)) {
      const message = new Notification(one.error ? `“${one.title}” could not be made` : `“${one.title}” is ready`,
        { body: one.error || "Your audiobook is finished.", icon: "/static/icon.svg", tag: `audiobook-${one.id}` });
      message.onclick = () => { window.focus(); location.hash = `#/book/${one.book}`; message.close(); };
    }
  }
  told = last;
}

let power = {};
function drawPower(now) {
  if (now.problem && now.problem !== power.problem) complain(new Error(now.problem));
  power = now;
  for (const box of document.querySelectorAll(".power input")) box.checked = power.on;
  const making = job && job.kind === "audiobook";
  for (const label of document.querySelectorAll(".power")) label.hidden = !(working() && making);
  $("countdown").hidden = power.seconds === null;
  $("countdown").firstChild.textContent = `Everything is made. The computer turns off in ${power.seconds} seconds.`;
}

let ending = "";  // what the running job was asked: to pause, or to stop (then this is the kind of job)
let engine = {};
async function poll() {
  try {
    const before = job && { ...job };
    const state = await api("GET", "/state");
    job = state.job;
    preparing = here || state.preparing;
    drawOnce();
    if (state.engine.notice && state.engine.notice !== engine.notice) complain(new Error(state.engine.notice));
    engine = state.engine;
    $("engine").textContent = engine.name ? `Now using the ${engine.name}` : "";
    if (!working()) ending = "";
    if (!$("settings").hidden && (before?.state !== job?.state || before?.chapter !== job?.chapter || before?.id !== job?.id)) await loadTests();
    drawTests();
    tellEnded(state.ended);
    drawPower(state.power);
    const queued = queue.join() !== state.queue.join();
    queue = state.queue;
    if (state.adding.total) $("add").textContent = `Reading page ${state.adding.done} of ${state.adding.total}…`;
    // The next book of the queue may have started already.
    const ended = before && job && (before.state !== job.state && !working() || before.id !== job.id);
    if (ended && before.id === job.id && job.state === "failed") complain(new Error(job.kind !== "audiobook" ? job.error : `The audiobook could not be made: ${job.error}`));
    if (ended && book && (book.id === before.book || book.id === job.book)) {
      await flush();
      const { id } = book;
      if (!showAgain(id, await api("GET", `/books/${id}`))) throw new Error("Another page was opened.");
      if (book.problem && job.state === "done") complain(new Error(book.problem));
      if (before.kind === "audiobook") loadPlayer();
      else if (before.kind === "cast") await openChapter(current);
      else if (before.kind === "voice" && job.state === "done") $("people").querySelector(".own-voices button:not(.star)")?.click();  // Listen
    } else if (book) { drawJob(); if (queued) drawFacts(); }
    if (!$("books").hidden && (queued || before && job && (before.state !== job.state || before.id !== job.id))) showBooks();
    else if (!$("books").hidden && working()) {
      const at = ($("list").books || []).findIndex((b) => b.id === job.book);
      const shown = $("list").children[at]?.querySelector(".status");
      if (shown) shown.textContent = status($("list").books[at])[1];
    }
  } catch { /* the next action explains that the app is not running */ }
  setTimeout(poll, working() || preparing || $("add").disabled || power.seconds !== null ? 700 : 3000);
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

// Windows does not replace or delete a file that the player still has open.
function letGo() {
  const audio = $("audio");
  if (!audio.hasAttribute("src")) return;
  audio.removeAttribute("src");
  audio.load();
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
  const own = await api("GET", "/own-voices");
  for (const name of ["voice", "female", "male"]) fill(form.elements[name], voiceMenu(name, own.filter((v) => v.favorite || v.voice === settings[name])), settings[name]);
  const ollama = await api("GET", "/ollama");
  const missing = !ollama.models.includes(settings.ollama_model);
  fill(form.elements.ollama_model, [...ollama.models, ...(missing ? [settings.ollama_model] : [])].map((m) => [m, m]), settings.ollama_model);
  $("ollama").textContent = ollama.problem || (missing ? `Not downloaded yet. Run: ollama pull ${settings.ollama_model}` : "");
  fill(form.elements.speed, speeds(settings.speed), settings.speed);
  for (const [name, value] of Object.entries(settings)) {
    const field = form.elements[name];
    if (field.type === "checkbox") field.checked = value; else field.value = value;
  }
  $("folder-error").textContent = "";
  await loadTests();
});

const TESTS = [["kokoro", "Kokoro voices"], ["qwen", "Qwen voices"], ["people", "Finding the characters, with Ollama"],
  ["speakers", "Finding who says each line"], ["check", "Checking for mistakes"]];
const testing = () => working() && job.kind === "test";
let tests = null;

function testResult({ error, speed, unit, device, trouble }) {
  if (error) return `Did not work: ${error}`;
  const why = trouble && !/^The graphics card/.test(trouble) ? `The graphics card could not be used: ${trouble}` : trouble;
  return `${speed.toLocaleString("en")} ${unit}${device ? `, on the ${device}` : ""}${why ? `. ${why}` : ""}`;
}

const testedAt = ({ when, version }) => `Tested ${new Date(when * 1000).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" })}, version ${version}`;

function drawTests() {
  if (!tests || $("settings").hidden) return;
  $("version").textContent = `Audiobook Maker ${tests.version}`;
  const { computer, results } = tests;
  $("computer").textContent = computer ? `${computer.card || "No graphics card that the app can use"}. ${computer.threads} processor threads. ${computer.system}` : "";
  $("tests").replaceChildren(...TESTS.map(([part, name]) => {
    const found = results[part], now = testing() && job.chapter === part;
    const text = element("span", {}, name);
    if (now) text.append(element("small", { textContent: "Testing…" }));
    else if (found) {
      text.append(element("small", { textContent: testResult(found), className: found.error || found.trouble ? "bad" : "" }),
        element("small", { textContent: testedAt(found) }));
    } else text.append(element("small", { textContent: "Not tested yet" }));
    const button = element("button", { textContent: "Test", onclick: () => runTests(part) });
    button.setAttribute("aria-label", `Test: ${name}`);
    return element("div", { className: "line" }, text, once("task", button, working));
  }));
  const all = $("test-all");
  all.textContent = !testing() ? "Test all" : ending === "test" ? "Stopping…" : "Stop";
  all.disabled = testing() ? ending === "test" : Boolean(blocked("task"));
}

const loadTests = attempt(async () => { tests = await api("GET", "/tests"); drawTests(); });

const runTests = attempt(async (part) => {
  if (testing()) {
    ending = "test";
    await api("POST", "/stop");
  } else {
    await api("POST", "/tests", { part });
    ({ job } = await api("GET", "/state"));
  }
  drawTests();
});

const copyReport = attempt(async () => {
  const { computer, results } = tests;
  await navigator.clipboard.writeText([$("version").textContent, $("computer").textContent,
    ...TESTS.map(([part, name]) => `${name}: ${results[part] ? `${testResult(results[part])} (${testedAt(results[part])})` : "not tested"}`)].filter(Boolean).join("\n"));
  tell(computer ? "Copied. Paste it where you ask for help." : "Copied. Test the parts first to include their speed.");
});

async function saveSetting({ target }) {
  if (target.name === "notify" && target.checked) {
    const answer = window.Notification ? await Notification.requestPermission() : "denied";
    if (answer !== "granted") {
      target.checked = false;
      complain(new Error("Your browser does not allow messages from this page. Allow notifications for it in the browser, next to the address."));
      return;
    }
  }
  const value = target.type === "checkbox" ? target.checked : target.name === "speed" ? Number(target.value) : target.value;
  try {
    ({ notify } = await api("PATCH", "/settings", { [target.name]: value }));
    $("folder-error").textContent = "";
  } catch (error) {
    if (target.name === "output_folder") $("folder-error").textContent = error.message; else complain(error);
  }
}

const restoreBackup = attempt(async (file) => {
  const button = $("restore-backup"), form = new FormData();
  form.append("backup", file);
  button.disabled = true;
  button.textContent = "Restoring…";
  try {
    const { books, voices: made, settings, failed } = await api("POST", "/backup", form);
    const count = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
    if (settings) await showSettings();
    const added = books || made ? `Added ${count(books, "book")} and ${count(made, "voice")}.` : "Everything in this backup was already here.";
    tell(failed.length ? `${added} These could not be read: ${failed.join(", ")}.` : added, failed.length > 0);
  } finally {
    button.disabled = false;
    button.textContent = "Choose file";
  }
});

// Pages

async function route() {
  await flush();
  stopSample();
  $("audio").pause();
  if ($("ask").open) $("ask").close("no");
  if ($("who").matches(":popover-open")) $("who").hidePopover();
  book = null;
  const [, page, id] = location.hash.split("/");
  const name = ["book", "voices", "settings"].includes(page) ? page : "books";
  for (const main of document.querySelectorAll("main")) main.hidden = main.id !== name || name === "book";  // a book is shown once it is loaded
  for (const tab of document.querySelectorAll(".tabs a")) tab.classList.toggle("on", tab.dataset.tab === (name === "book" ? "books" : name));
  scrollTo(0, 0);
  part = "text";
  speakersShown = false;
  if (name === "book") await attempt(openBook)(id);
  else if (name === "settings") await showSettings();
  else if (name === "voices") await showVoices();
  else await showBooks();
}

async function start() {
  voices = await api("GET", "/voices");
  ({ notify } = await api("GET", "/settings"));

  // While a book is opened or left, there is nothing to change yet.
  for (const kind of ["click", "input", "change"]) {
    $("book").addEventListener(kind, (event) => { if (!book) event.stopImmediatePropagation(); }, true);
  }
  $("add").onclick = () => $("file").click();
  $("file").onchange = () => { addBooks([...$("file").files]); $("file").value = ""; };
  $("voice").onchange = () => change("PATCH", `/books/${book.id}`, { voice: $("voice").value });
  $("speed").onchange = () => change("PATCH", `/books/${book.id}`, { speed: Number($("speed").value) });
  editField("title", () => `/books/${book.id}`, "title");
  editField("author", () => `/books/${book.id}`, "author");
  for (const field of ["series", "number", "narrator"]) editField(field, () => `/books/${book.id}`, field, false);
  $("series").onfocus = loadSeries;
  $("number").onchange = attempt(async () => { const { id } = book; await flush(); if (book?.id === id) drawBook(); });
  $("series").onchange = attempt(async () => {
    const { id } = book;
    await flush();
    if (book?.id !== id) return;
    drawBook();
    // Voices that nobody chose were taken over already. Ask about the others.
    if (book.series_books.length && (await api("GET", `/books/${id}/series-voices`)).differs && book?.id === id) await seriesVoices();
  });
  $("change-cover").onclick = () => $("cover-file").click();
  $("cover-file").onchange = attempt(async () => {
    const [file] = $("cover-file").files;
    if (file) await changeCover(file);
    $("cover-file").value = "";
  });
  $("original-cover").onclick = () => change("DELETE", `/books/${book.id}/cover`);
  $("series-voices").onclick = seriesVoices;
  $("test-all").onclick = () => runTests(null);
  $("copy-report").onclick = copyReport;
  $("restore-backup").onclick = () => $("backup-file").click();
  $("backup-file").onchange = async () => {
    const [file] = $("backup-file").files;
    $("backup-file").value = "";
    if (file) await restoreBackup(file);
  };
  for (const box of document.querySelectorAll(".power input")) {
    box.onchange = attempt(async () => {
      try { drawPower(await api("POST", "/power", { on: box.checked })); } catch (error) { box.checked = power.on; throw error; }
    });
  }
  $("countdown").lastChild.onclick = attempt(async () => drawPower(await api("POST", "/power", { on: false })));
  editField("chapter-title", () => chapterPath(current), "title");
  editField("text", () => chapterPath(current), "text", false);
  $("all").onchange = () => change("PATCH", `/books/${book.id}/chapters`, { include: $("all").checked });
  $("listen").onclick = listen;
  for (const tab of document.querySelectorAll("[data-part]")) tab.onclick = () => { part = tab.dataset.part; drawPart(); };
  $("view").onclick = attempt(async () => {
    speakersShown = !speakersShown;
    if (speakersShown) await openChapter(current);  // the text may have been edited
    drawPart();
  });
  $("find").onclick = findCast;
  $("all-people").onchange = () => {
    const { checked } = $("all-people");
    ticked = new Set(checked ? book.cast.map((p) => p.id) : []);
    for (const box of $("people").querySelectorAll("li > input[type=checkbox]")) box.checked = checked;
    drawTicked();
  };
  $("fit-chosen").onclick = voicesForTicked("fit", "Choose voices", (who) => `Let Ollama choose the ready-made Qwen voice that fits ${who} best? This replaces the voices they have now.`);
  $("make-chosen").onclick = voicesForTicked("voices", "Make voices", (who) => `Make an own voice for ${who}? Ollama writes a prompt from the book, and Qwen makes the voice. Characters who already have an own voice get that one.`);
  $("add-person").onclick = addPerson;
  $("more").onchange = () => {
    const action = $("more").value;
    $("more").value = "";
    moreForChapter(action);
  };
  $("remove").onclick = attempt(async () => {
    if (await removeBook(book)) location.hash = "#/";
  });
  const make = async () => {
    await flush();
    await (queue.includes(book.id) ? api("DELETE", `/queue/${book.id}`) : api("POST", `/books/${book.id}/make`));
    ({ job, queue } = await api("GET", "/state"));
    if (book) drawBook();
  };
  $("queue-start").onclick = attempt(async () => { await api("POST", "/queue/start"); await showBooks(); });
  $("add-word").onclick = addWord;
  $("again").onclick = readAgain;
  $("make").onclick = attempt(make);
  $("pause").onclick = attempt(async () => {
    if (!working(book.id)) { await make(); return; }
    ending = "pause";
    drawJob();
    await api("POST", "/pause");
  });
  $("stop").onclick = attempt(async () => {
    const id = book.id;
    if (!working(id) || job.kind === "audiobook") {
      if (!(await ask("Stop making this audiobook? What was read so far is thrown away. To continue later, use Pause.", "Stop"))) return;
      if (working(id)) ending = "audiobook";
      await api("POST", `/books/${id}/stop`);
    } else {
      ending = job.kind;
      await api("POST", "/stop");
    }
    if (!book || book.id !== id) return;
    book = await api("GET", `/books/${id}`);
    drawBook();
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
    const dropped = [...event.dataTransfer.files];
    if (book && dropped.length === 1 && dropped[0].type.startsWith("image/")) attempt(changeCover)(dropped[0]);
    else addBooks(dropped);
  });

  addEventListener("hashchange", route);
  await route();
  poll();
}

start().catch(complain);
