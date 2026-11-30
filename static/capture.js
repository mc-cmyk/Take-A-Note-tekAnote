// The capture page: type a note, check what the app read from it, save.
// All parsing lives in parser.js (window.TekParser) and runs in the browser;
// note text only ever goes to this app's own /api/entries.

const { analyze } = window.TekParser;

const form = document.getElementById("capture");
const note = document.getElementById("note");
const preview = document.getElementById("preview");
const categorySelect = document.getElementById("category");
const fields = {
  category: document.getElementById("category-field"),
  date: document.getElementById("date-field"),
  time: document.getElementById("time-field"),
};
// Labels shown to the user; the parser's "Low" is presented as "Review"
const LEVELS = { High: "High confidence", Low: "Review", Unclassified: "Unclassified" };
const badge = document.getElementById("confidence");
const catReason = document.getElementById("cat-reason");
const dueDate = document.getElementById("due-date");
const dueTime = document.getElementById("due-time");
const dateSource = document.getElementById("date-source");
const timeSource = document.getElementById("time-source");
const warning = document.getElementById("when-warning");
const resetBtn = document.getElementById("reset");
const status = document.getElementById("status");

const PAUSE_MS = 350;          // wait for a typing pause before updating the preview
const UNDO_MS = 10000;         // how long the undo button stays up

// Fields the user has set by hand. Live parsing never overwrites those.
let edited = { category: false, date: false, time: false };
let latest = analyze("");      // the newest prediction, sent along as what was predicted
let pauseTimer = null;
let undoTimer = null;
let saving = false;

// ---------- preview ----------

function refresh() {
  clearTimeout(pauseTimer);
  const text = note.value;
  latest = analyze(text, new Date());

  if (!edited.category) categorySelect.value = latest.category || "";
  if (!edited.date) dueDate.value = latest.when.date || "";
  if (!edited.time) dueTime.value = latest.when.time || "";
  describe();
}

// The words beside each field: how sure the guess is, and where it came from
function describe() {
  const w = latest.when;
  const quote = s => `“${s}”`;

  const empty = !note.value.trim();
  if (empty && !edited.category) {
    setBadge("", "");
    catReason.textContent = "";
  } else if (edited.category) {
    setBadge("Confirmed by you", "user");
    catReason.textContent = latest.category && selected() !== latest.category
      ? `Suggested: ${latest.category}` : "";
  } else {
    setBadge(LEVELS[latest.confidence], latest.confidence.toLowerCase());
    if (latest.confidence === "Unclassified") {
      catReason.textContent = latest.candidates.length > 1
        ? `Could be ${latest.candidates.join(" or ")}. Pick one.`
        : "No clear category. Pick one.";
    } else {
      const why = latest.reasons.map(r => (r === "has a date" ? "it has a date" : quote(r))).join(", ");
      catReason.textContent = `From ${why}`;
    }
  }

  // Empty fields read as a neutral "None"; a friendly day name sits beside a date
  const day = dueDate.value ? dayName(dueDate.value) : "";
  if (!dueDate.value) dateSource.textContent = "None";
  else if (edited.date) dateSource.textContent = `${day} · set by you`;
  else if (w.fixes.length) dateSource.textContent = `${day} · read ${quote(w.fixes[0].from)} as ${quote(w.fixes[0].to)}`;
  else if (w.dateText) dateSource.textContent = `${day} · from ${quote(w.dateText)}${w.dateAssumed ? ", approximate" : ""}`;
  else dateSource.textContent = `${day} · assumed from the time`;

  if (!dueTime.value) timeSource.textContent = "None";
  else if (edited.time) timeSource.textContent = "Set by you";
  else if (w.timeText) timeSource.textContent = `From ${quote(w.timeText)}${w.timeAssumed ? ", AM/PM assumed" : ""}`;

  // Suggested (dashed) versus confirmed (solid) versus nothing (muted)
  mark(fields.category, categorySelect.value, edited.category);
  mark(fields.date, dueDate.value, edited.date);
  mark(fields.time, dueTime.value, edited.time);

  warning.hidden = !w.invalid;
  warning.textContent = w.invalid ? `${w.invalid}, so no date was set. Choose one below if you meant one.` : "";
  resetBtn.hidden = !(edited.category || edited.date || edited.time);
  preview.classList.remove("needs-category");
}

function mark(field, value, confirmed) {
  field.dataset.state = !value ? "none" : confirmed ? "confirmed" : "suggested";
}

function dayName(iso) {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(y, m - 1, d).toLocaleDateString(undefined, { weekday: "long", month: "short", day: "numeric" });
}

function setBadge(label, level) {
  badge.hidden = !label;
  badge.textContent = label;
  badge.dataset.level = level;
}

function selected() {
  return categorySelect.value || null;
}

note.addEventListener("input", () => {
  clearTimeout(pauseTimer);
  pauseTimer = setTimeout(refresh, PAUSE_MS);
});

categorySelect.addEventListener("change", () => { edited.category = true; describe(); });
dueDate.addEventListener("input", () => { edited.date = true; describe(); });
dueTime.addEventListener("input", () => { edited.time = true; describe(); });

resetBtn.addEventListener("click", () => {
  edited = { category: false, date: false, time: false };
  refresh();
  note.focus();
});

// ---------- saving ----------

async function save() {
  if (saving) return;
  refresh();                                   // never save a stale preview
  const text = note.value.trim();
  if (!text) return;

  const category = selected();
  if (!category) {
    // Ambiguous notes are never filed silently: the user picks
    preview.classList.add("needs-category");
    say("Choose a category for this note, then press Enter to save.", "error");
    categorySelect.focus();
    return;
  }
  if (dueTime.value && !dueDate.value) {
    say("Add a date for that time, or clear the time.", "error");
    dueDate.focus();
    return;
  }

  const due_at = dueDate.value ? (dueTime.value ? `${dueDate.value}T${dueTime.value}` : dueDate.value) : null;
  const snapshot = { text: note.value, category, date: dueDate.value, time: dueTime.value };

  saving = true;
  let res;
  try {
    res = await fetch("/api/entries", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        text,
        category,
        due_at,
        predicted_category: latest.category,     // null when it was unclassified
        predicted_due_at: latest.when.due,
      }),
    });
  } catch {
    res = null;
  } finally {
    saving = false;
  }

  if (!res || !res.ok) {
    // The note stays in the box exactly as it was
    const body = res ? await res.json().catch(() => ({})) : {};
    say(res ? `Not saved: ${body.error || "the server refused it"}. Your note is still here.`
            : "Not saved: couldn't reach tekAnote. Your note is still here.", "error");
    note.classList.add("failed");
    setTimeout(() => note.classList.remove("failed"), 1200);
    note.focus();
    return;
  }

  const { id } = await res.json();
  note.value = "";
  edited = { category: false, date: false, time: false };
  refresh();
  note.focus();
  offerUndo(id, snapshot, due_at);
}

function offerUndo(id, snapshot, due_at) {
  clearTimeout(undoTimer);
  status.className = "status ok";
  status.textContent = `Saved to ${snapshot.category}${due_at ? ` · ${friendly(due_at)}` : ""}. `;
  const undo = document.createElement("button");
  undo.type = "button";
  undo.className = "btn link";
  undo.textContent = "Undo";
  undo.addEventListener("click", () => takeBack(id, snapshot));
  status.append(undo);
  undoTimer = setTimeout(() => { status.textContent = ""; status.className = "status"; }, UNDO_MS);
}

async function takeBack(id, snapshot) {
  clearTimeout(undoTimer);
  let ok = false;
  try {
    ok = (await fetch(`/api/entries/${id}?undo=1`, { method: "DELETE" })).ok;
  } catch { /* reported below */ }
  if (!ok) {
    say("Couldn't undo. The note is still saved; you can delete it on the Notes page.", "error");
    return;
  }
  // Put the note back as it was when saved, including the user's own choices
  note.value = snapshot.text;
  refresh();
  edited = { category: true, date: true, time: true };
  categorySelect.value = snapshot.category;
  dueDate.value = snapshot.date;
  dueTime.value = snapshot.time;
  describe();
  say("Undone. Your note is back in the box.", "ok");
  note.focus();
}

function friendly(due) {
  const [y, m, d] = due.slice(0, 10).split("-").map(Number);
  const day = new Date(y, m - 1, d).toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" });
  if (!due.includes("T")) return day;
  const [h, min] = due.slice(11).split(":").map(Number);
  return `${day}, ${new Date(y, m - 1, d, h, min).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })}`;
}

function say(message, kind) {
  clearTimeout(undoTimer);
  status.className = `status ${kind}`;
  status.textContent = message;
}

// ---------- keys ----------

// Enter saves from the note and from any field in the preview; Shift+Enter is a new line.
form.addEventListener("keydown", e => {
  if (e.key !== "Enter" || e.shiftKey || e.isComposing) return;
  if (e.target.tagName === "BUTTON") return;   // let buttons (Undo, Save) click as usual
  e.preventDefault();
  save();
});
form.addEventListener("submit", e => { e.preventDefault(); save(); });

// Escape anywhere on the page puts the cursor back in the box
document.addEventListener("keydown", e => {
  if (e.key === "Escape") note.focus();
});

// Show the empty "None" state before anything is typed
refresh();
