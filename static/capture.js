const note = document.getElementById("note");

// ---------- date / time reading ----------

const WEEKDAYS = { sun: 0, mon: 1, tue: 2, wed: 3, thu: 4, fri: 5, sat: 6 };
// Exact day/month spellings, so words like "friend", "money" or "mark" don't count
const DAY = "(sun|mon|tue|wed|thu|fri|sat)(?:day|sday|nesday|rsday|urday|s|r|rs)?";
const MONTH = "(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)(?:uary|ruary|ch|il|e|y|ust|t|tember|ober|ember)?";
const MONTHS = { jan: 0, feb: 1, mar: 2, apr: 3, may: 4, jun: 5, jul: 6, aug: 7, sep: 8, oct: 9, nov: 10, dec: 11 };

function pad(n) { return String(n).padStart(2, "0"); }
function isoDate(d) { return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; }

function parseTime(t) {
  let m = t.match(/\b(\d{1,2})(?::([0-5]\d))?\s*(am|pm)\b/);
  if (m) {
    let h = Number(m[1]) % 12;
    if (m[3] === "pm") h += 12;
    return h < 24 ? `${pad(h)}:${m[2] || "00"}` : null;
  }
  m = t.match(/\b([01]?\d|2[0-3]):([0-5]\d)\b/);
  if (m) return `${pad(Number(m[1]))}:${m[2]}`;
  if (/\bnoon\b/.test(t)) return "12:00";
  return null;
}

function parseDate(t, time) {
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const now = new Date();
  const passed = time && time <= `${pad(now.getHours())}:${pad(now.getMinutes())}`;
  const addDays = n => { const d = new Date(today); d.setDate(d.getDate() + n); return d; };

  if (/\btoday\b|\btonight\b/.test(t)) return today;
  if (/\b(tomorrow|tmrw|tmr)\b/.test(t)) return addDays(1);

  let m = t.match(new RegExp(`\\b(next\\s+)?${DAY}\\b`));
  if (m) {
    let diff = (WEEKDAYS[m[2]] - today.getDay() + 7) % 7;
    if (diff === 0 && passed) diff = 7;
    // "next fri" on a Thursday means the Friday of next week (weeks start Monday)
    const daysLeftInWeek = (7 - today.getDay()) % 7;
    if (m[1] && diff <= daysLeftInWeek) diff += 7;
    return addDays(diff);
  }

  // "sep 21" or "21 sep"
  m = t.match(new RegExp(`\\b${MONTH}\\.?\\s+(\\d{1,2})\\b`))
   || t.match(new RegExp(`\\b(\\d{1,2})\\s+${MONTH}\\b`));
  if (m) {
    const [month, day] = isNaN(m[1]) ? [MONTHS[m[1]], Number(m[2])] : [MONTHS[m[2]], Number(m[1])];
    return upcoming(today, month, day);
  }

  // "9/21"
  m = t.match(/\b(\d{1,2})\/(\d{1,2})\b/);
  if (m) return upcoming(today, Number(m[1]) - 1, Number(m[2]));

  if (time) return passed ? addDays(1) : today;
  return null;
}

// This year's date, or next year's if it has already passed
function upcoming(today, month, day) {
  const d = new Date(today.getFullYear(), month, day);
  if (d.getMonth() !== month) return null;  // e.g. Feb 31
  if (d < today) d.setFullYear(d.getFullYear() + 1);
  return d;
}

function parseWhen(text) {
  const t = text.toLowerCase();
  const time = parseTime(t);
  const date = parseDate(t, time);
  return { date: date ? isoDate(date) : null, time };
}

// ---------- category suggestion ----------

// Simple keyword rules; to be replaced by a smarter parser
function suggest(text, hasDate) {
  const t = text.toLowerCase();
  if (/\b(quiz|exam|test|long test)\b/.test(t)) return "Quiz";
  if (/\b(todo|finish|submit|do|make|pass)\b/.test(t)) return "Task";
  if (/\b(idea|maybe|what if)\b/.test(t)) return "Idea";
  if (/\b(remember|don't forget|dont forget)\b/.test(t)) return "To remember";
  if (hasDate) return "Schedule";
  return null;
}

// ---------- saving ----------

// Enter saves. Shift+Enter starts a new line.
note.addEventListener("keydown", async e => {
  if (e.key !== "Enter" || e.shiftKey) return;
  e.preventDefault();

  const text = note.value.trim();
  if (!text) return;

  const found = parseWhen(text);
  const due_at = found.date ? (found.time ? `${found.date}T${found.time}` : found.date) : null;
  const category = suggest(text, Boolean(found.date)) || "To remember";

  note.value = "";
  const res = await fetch("/api/entries", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text, category, suggested: category, due_at }),
  });

  if (!res.ok) {
    note.value = text;  // hand the note back rather than losing it
    note.classList.add("failed");
    setTimeout(() => note.classList.remove("failed"), 1200);
  }
});

// Escape anywhere on the page puts the cursor back in the box
document.addEventListener("keydown", e => { if (e.key === "Escape") note.focus(); });
