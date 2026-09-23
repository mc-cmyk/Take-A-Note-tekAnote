import sqlite3
from datetime import date, datetime, timedelta

from flask import Flask, Response, g, jsonify, redirect, render_template, request, url_for

app = Flask(__name__)
DATABASE = "tekanote.db"
CATEGORIES = ["Idea", "To remember", "Schedule", "Quiz", "Task"]
KINDS = ["class", "work", "other"]
DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
ICS_DAYS = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
DEFAULT_SETTINGS = {"wake_time": "07:00", "bed_time": "23:00", "sleep_goal": "8"}
REMINDER_GROUPS = [("important", "Important"), ("overdue", "Overdue"), ("today", "Today"),
                   ("week", "Next 7 days"), ("later", "Later"), ("undated", "No date yet")]
ENTRY_MINUTES = 60      # how long a timed note is assumed to take
MIN_SLOT_MINUTES = 30   # shorter gaps are not offered as free time


# ---------- database ----------

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    with sqlite3.connect(DATABASE) as db:
        db.row_factory = sqlite3.Row
        db.execute("""
            CREATE TABLE IF NOT EXISTS entries (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                text        TEXT NOT NULL,
                category    TEXT NOT NULL,
                suggested   TEXT,                 -- what the app guessed
                due_at      TEXT,                 -- 'YYYY-MM-DDTHH:MM' or 'YYYY-MM-DD' (local time)
                status      TEXT NOT NULL DEFAULT 'planned',  -- planned | done
                created_at  TEXT NOT NULL,
                done_at     TEXT
            )
        """)
        # Recurring parts of the week that cannot be moved: classes, work shifts
        db.execute("""
            CREATE TABLE IF NOT EXISTS fixed_blocks (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                title       TEXT NOT NULL,
                kind        TEXT NOT NULL DEFAULT 'class',    -- class | work | other
                weekdays    TEXT NOT NULL,        -- '0,2,4' with Monday = 0
                start_time  TEXT NOT NULL,        -- 'HH:MM'
                end_time    TEXT NOT NULL,
                active_from TEXT,                 -- 'YYYY-MM-DD', optional
                active_to   TEXT
            )
        """)
        # Added after the first release, so existing databases need the column bolted on
        columns = {r[1] for r in db.execute("PRAGMA table_info(entries)")}
        if "important" not in columns:
            db.execute("ALTER TABLE entries ADD COLUMN important INTEGER NOT NULL DEFAULT 0")

        # A block used to be one row covering several weekdays at a single time. The days of a
        # class rarely run at the same hour, so each weekday now gets its own row, and group_id
        # is what still makes those rows one block to edit.
        columns = {r[1] for r in db.execute("PRAGMA table_info(fixed_blocks)")}
        if "note" not in columns:
            db.execute("ALTER TABLE fixed_blocks ADD COLUMN note TEXT")
        if "group_id" not in columns:
            db.execute("ALTER TABLE fixed_blocks ADD COLUMN group_id INTEGER")
            db.execute("UPDATE fixed_blocks SET group_id = id")
            for row in db.execute("SELECT * FROM fixed_blocks WHERE weekdays LIKE '%,%'").fetchall():
                days = row["weekdays"].split(",")
                db.execute("UPDATE fixed_blocks SET weekdays = ? WHERE id = ?", (days[0], row["id"]))
                for day in days[1:]:
                    db.execute(
                        """INSERT INTO fixed_blocks (title, kind, weekdays, start_time, end_time,
                           active_from, active_to, group_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        (row["title"], row["kind"], day, row["start_time"], row["end_time"],
                         row["active_from"], row["active_to"], row["group_id"]),
                    )

        db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.execute("""
            CREATE TABLE IF NOT EXISTS sleep_log (
                wake_date TEXT PRIMARY KEY,       -- the morning the user woke up
                slept_at  TEXT NOT NULL,          -- 'HH:MM', usually the evening before
                woke_at   TEXT NOT NULL
            )
        """)
        for key, value in DEFAULT_SETTINGS.items():
            db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, value))


def settings():
    rows = get_db().execute("SELECT key, value FROM settings").fetchall()
    return {**DEFAULT_SETTINGS, **{r["key"]: r["value"] for r in rows}}


# ---------- time helpers ----------

def to_minutes(hhmm):
    hours, minutes = hhmm.split(":")
    return int(hours) * 60 + int(minutes)


def to_hhmm(total):
    return f"{total // 60:02d}:{total % 60:02d}"


def clock(hhmm):
    """'13:30' as people actually say it: 1:30 PM. On the hour, the :00 is dropped."""
    if not hhmm:
        return ""
    hours, minutes = int(hhmm[:2]), int(hhmm[3:5])
    suffix = "AM" if hours < 12 else "PM"
    hours = hours % 12 or 12
    return f"{hours}:{minutes:02d} {suffix}" if minutes else f"{hours} {suffix}"


def free_slots(busy, day_start, day_end):
    """Gaps left in the waking day once the busy periods are taken out."""
    slots = []
    cursor = day_start
    for start, end in sorted(busy):
        start, end = max(start, day_start), min(end, day_end)
        if start > cursor and start - cursor >= MIN_SLOT_MINUTES:
            slots.append((cursor, start))
        cursor = max(cursor, end)
    if day_end - cursor >= MIN_SLOT_MINUTES:
        slots.append((cursor, day_end))
    return slots


def blocks_on(blocks, day):
    result = []
    for b in blocks:
        if str(day.weekday()) not in b["weekdays"].split(","):
            continue
        if b["active_from"] and day.isoformat() < b["active_from"]:
            continue
        if b["active_to"] and day.isoformat() > b["active_to"]:
            continue
        result.append(b)
    return sorted(result, key=lambda b: b["start_time"])


# ---------- pages ----------

@app.route("/")
def capture():
    return render_template("index.html", categories=CATEGORIES)


@app.route("/schedule")
def schedule():
    start = week_start(request.args.get("week"))
    end = start + timedelta(days=7)
    rows = entries_between(start, end)
    blocks = get_db().execute("SELECT * FROM fixed_blocks").fetchall()

    cfg = settings()
    day_start = to_minutes(cfg["wake_time"])
    day_end = to_minutes(cfg["bed_time"])
    if day_end <= day_start:
        day_end = 24 * 60

    days = []
    for i in range(7):
        day = start + timedelta(days=i)
        day_blocks = blocks_on(blocks, day)
        entries = [r for r in rows if r["due_at"][:10] == day.isoformat()]

        busy = [(to_minutes(b["start_time"]), to_minutes(b["end_time"])) for b in day_blocks]
        for e in entries:
            if "T" in e["due_at"]:
                at = to_minutes(e["due_at"][11:16])
                busy.append((at, at + ENTRY_MINUTES))

        slots = free_slots(busy, day_start, day_end)
        rows_out = [{"type": "block", "start": b["start_time"], "end": b["end_time"],
                  "title": b["title"], "kind": b["kind"], "note": b["note"] or ""} for b in day_blocks]
        rows_out += [{"type": "entry", "start": e["due_at"][11:16] if "T" in e["due_at"] else "",
                   "entry": e} for e in entries]
        rows_out += [{"type": "free", "start": to_hhmm(s), "end": to_hhmm(t),
                   "label": human_length(t - s)} for s, t in slots]

        days.append({
            "date": day,
            "is_today": day == date.today(),
            "rows": sorted(rows_out, key=lambda i: i["start"]),
            "free_minutes": sum(t - s for s, t in slots),
        })

    last = end - timedelta(days=1)
    return render_template(
        "schedule.html",
        days=days,
        start=start,
        end=last,
        month_label=month_label(start, last),
        prev_week=(start - timedelta(days=7)).isoformat(),
        next_week=end.isoformat(),
        free_total=human_length(sum(d["free_minutes"] for d in days)),
        has_blocks=bool(blocks),
        undated=get_db().execute(
            "SELECT * FROM entries WHERE due_at IS NULL ORDER BY created_at DESC"
        ).fetchall(),
    )


@app.route("/reminders", methods=["GET", "POST"])
def reminders():
    db = get_db()
    if request.method == "POST":
        action = request.form.get("action")
        entry_id = request.form.get("id")

        if action == "star":
            db.execute("UPDATE entries SET important = 1 - important WHERE id = ?", (entry_id,))
            db.commit()

        elif action == "done":
            row = db.execute("SELECT status FROM entries WHERE id = ?", (entry_id,)).fetchone()
            if row and row["status"] == "done":
                db.execute("UPDATE entries SET status = 'planned', done_at = NULL WHERE id = ?", (entry_id,))
            elif row:
                db.execute(
                    "UPDATE entries SET status = 'done', done_at = ? WHERE id = ?",
                    (datetime.now().isoformat(timespec="seconds"), entry_id),
                )
            db.commit()

        return redirect(url_for("reminders"))

    open_rows = db.execute("SELECT * FROM entries WHERE status != 'done'").fetchall()
    groups = {key: [] for key, _ in REMINDER_GROUPS}
    for row in sorted(open_rows, key=reminder_order):
        groups[reminder_group(row)].append(dict(row, when=when_label(row["due_at"])))

    return render_template(
        "reminders.html",
        groups=[(label, groups[key], key) for key, label in REMINDER_GROUPS if groups[key]],
        nothing_open=not open_rows,
        overdue_count=len(groups["overdue"]),
        today_count=len(groups["today"]),
        starred_count=len(groups["important"]),
        done=[dict(r, when=when_label(r["due_at"])) for r in db.execute(
            "SELECT * FROM entries WHERE status = 'done' ORDER BY done_at DESC LIMIT 5").fetchall()],
    )


@app.route("/setup", methods=["GET", "POST"])
def setup():
    db = get_db()
    if request.method == "POST":
        action = request.form.get("action")

        if action == "save_block":
            title = (request.form.get("title") or "").strip()
            kind = request.form.get("kind")
            kind = kind if kind in KINDS else "other"
            active_from = request.form.get("active_from") or None
            active_to = request.form.get("active_to") or None

            # Each ticked day carries its own start and end; a day with bad times is dropped
            days = []
            for day in request.form.getlist("weekdays"):
                start = request.form.get(f"start_{day}")
                end = request.form.get(f"end_{day}")
                note = (request.form.get(f"note_{day}") or "").strip() or None
                if day.isdigit() and 0 <= int(day) < 7 and start and end and start < end:
                    days.append((day, start, end, note))

            if title and days:
                group = group_of(db, request.form.get("id"))
                if group:
                    db.execute("DELETE FROM fixed_blocks WHERE group_id = ?", (group,))
                for day, start, end, note in days:
                    cur = db.execute(
                        """INSERT INTO fixed_blocks (title, kind, weekdays, start_time, end_time,
                           note, active_from, active_to, group_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (title, kind, day, start, end, note, active_from, active_to, group),
                    )
                    if group is None:  # the first row of a new block names the group
                        group = cur.lastrowid
                        db.execute("UPDATE fixed_blocks SET group_id = ? WHERE id = ?", (group, group))
                db.commit()

        elif action == "delete_block":
            group = group_of(db, request.form.get("id"))
            if group:
                db.execute("DELETE FROM fixed_blocks WHERE group_id = ?", (group,))
                db.commit()

        elif action == "save_day":
            for key in ("wake_time", "bed_time", "sleep_goal"):
                value = request.form.get(key)
                if value:
                    db.execute("UPDATE settings SET value = ? WHERE key = ?", (value, key))
            db.commit()

        return redirect(url_for("setup"))

    blocks = db.execute("SELECT * FROM fixed_blocks ORDER BY start_time").fetchall()
    cfg = settings()

    editing = None
    group = group_of(db, request.args.get("edit"))
    if group:
        rows = db.execute("SELECT * FROM fixed_blocks WHERE group_id = ?", (group,)).fetchall()
        if rows:
            editing = {
                "id": group,
                "title": rows[0]["title"],
                "kind": rows[0]["kind"],
                "active_from": rows[0]["active_from"],
                "active_to": rows[0]["active_to"],
                "times": {r["weekdays"]: (r["start_time"], r["end_time"], r["note"] or "") for r in rows},
            }

    span = "all" if request.args.get("hours") == "all" else "fit"
    return render_template(
        "setup.html",
        blocks=grouped_blocks(blocks),
        day_names=list(enumerate(DAY_NAMES)),
        kinds=KINDS,
        cfg=cfg,
        editing=editing,
        span=span,
        **timetable(blocks, cfg, span),
    )


@app.route("/setup/print")
def setup_print():
    """The timetable on its own, for printing or saving as a PDF."""
    db = get_db()
    blocks = db.execute("SELECT * FROM fixed_blocks").fetchall()
    cfg = settings()
    span = "all" if request.args.get("hours") == "all" else "fit"
    return render_template("timetable_print.html", span=span, **timetable(blocks, cfg, span))


@app.route("/timetable.ics")
def timetable_ics():
    """Every block as a weekly repeating event, for a real calendar app."""
    rows = get_db().execute("SELECT * FROM fixed_blocks ORDER BY weekdays, start_time").fetchall()
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")

    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//tekAnote//EN", "CALSCALE:GREGORIAN"]
    for r in rows:
        weekday = int(r["weekdays"])
        first = first_occurrence(r["active_from"], weekday)
        start = datetime.combine(first, datetime.strptime(r["start_time"], "%H:%M").time())
        end = datetime.combine(first, datetime.strptime(r["end_time"], "%H:%M").time())

        rule = f"RRULE:FREQ=WEEKLY;BYDAY={ICS_DAYS[weekday]}"
        if r["active_to"]:
            # UNTIL is exclusive of anything later that day, so run it to the last second
            rule += f";UNTIL={date.fromisoformat(r['active_to']):%Y%m%d}T235959"

        lines += ["BEGIN:VEVENT", f"UID:tekanote-block-{r['id']}@tekanote", f"DTSTAMP:{stamp}",
                  f"DTSTART:{start:%Y%m%dT%H%M%S}", f"DTEND:{end:%Y%m%dT%H%M%S}", rule,
                  f"SUMMARY:{ics_escape(r['title'])}"]
        if r["note"]:
            lines.append(f"LOCATION:{ics_escape(r['note'])}")
        lines += [f"CATEGORIES:{ics_escape(r['kind'])}", "END:VEVENT"]
    lines.append("END:VCALENDAR")

    return ics_file(lines, "tekanote-timetable.ics")


def first_occurrence(active_from, weekday):
    """The first day the block runs on, counting from today or from its start date."""
    anchor = date.today()
    if active_from:
        anchor = max(anchor, date.fromisoformat(active_from))
    return anchor + timedelta(days=(weekday - anchor.weekday()) % 7)


@app.route("/sleep", methods=["GET", "POST"])
def sleep():
    db = get_db()
    if request.method == "POST":
        wake_date = request.form.get("wake_date")
        slept_at = request.form.get("slept_at")
        woke_at = request.form.get("woke_at")
        if wake_date and slept_at and woke_at:
            db.execute(
                """INSERT INTO sleep_log (wake_date, slept_at, woke_at) VALUES (?, ?, ?)
                   ON CONFLICT(wake_date) DO UPDATE SET slept_at = excluded.slept_at, woke_at = excluded.woke_at""",
                (wake_date, slept_at, woke_at),
            )
            db.commit()
        return redirect(url_for("sleep"))

    cfg = settings()
    goal = float(cfg["sleep_goal"])
    logged = {r["wake_date"]: r for r in db.execute(
        "SELECT * FROM sleep_log ORDER BY wake_date DESC LIMIT 30").fetchall()}

    nights, recorded = [], []
    for i in range(6, -1, -1):
        day = date.today() - timedelta(days=i)
        row = logged.get(day.isoformat())
        hours = sleep_hours(row["slept_at"], row["woke_at"]) if row else None
        if hours is not None:
            recorded.append(hours)
        nights.append({
            "date": day,
            "label": DAY_NAMES[day.weekday()],
            "hours": hours,
            "slept_at": row["slept_at"] if row else "",
            "woke_at": row["woke_at"] if row else "",
            # Bars are drawn against a scale that always leaves the goal line visible
            "percent": min(hours / max(goal + 2, 10) * 100, 100) if hours else 0,
            "short": hours is not None and hours < goal,
        })

    return render_template(
        "sleep.html",
        nights=nights,
        goal=goal,
        goal_percent=goal / max(goal + 2, 10) * 100,
        average=round(sum(recorded) / len(recorded), 1) if recorded else None,
        nights_met=sum(1 for h in recorded if h >= goal),
        nights_logged=len(recorded),
        today=date.today().isoformat(),
        bed_time=cfg["bed_time"],
        wake_time=cfg["wake_time"],
    )


# ---------- API ----------

@app.post("/api/entries")
def create_entry():
    data = request.get_json(force=True)
    text = (data.get("text") or "").strip()
    category = data.get("category")
    due_at = data.get("due_at") or None

    if not text:
        return jsonify(error="Text is required."), 400
    if category not in CATEGORIES:
        return jsonify(error="Unknown category."), 400
    if due_at and not valid_due(due_at):
        return jsonify(error="Invalid date."), 400

    db = get_db()
    cur = db.execute(
        "INSERT INTO entries (text, category, suggested, due_at, created_at) VALUES (?, ?, ?, ?, ?)",
        (text, category, data.get("suggested"), due_at, datetime.now().isoformat(timespec="seconds")),
    )
    db.commit()
    return jsonify(id=cur.lastrowid), 201


# ---------- calendar export (.ics) ----------

@app.route("/entries/<int:entry_id>.ics")
def entry_ics(entry_id):
    row = get_db().execute("SELECT * FROM entries WHERE id = ? AND due_at IS NOT NULL", (entry_id,)).fetchone()
    if row is None:
        return "Not found", 404
    return ics_response([row], f"tekanote-{entry_id}.ics")


@app.route("/schedule.ics")
def week_ics():
    start = week_start(request.args.get("week"))
    rows = entries_between(start, start + timedelta(days=7))
    return ics_response(rows, f"tekanote-week-{start.isoformat()}.ics")


def ics_response(rows, filename):
    now = datetime.now().strftime("%Y%m%dT%H%M%S")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//tekAnote//EN", "CALSCALE:GREGORIAN"]
    for r in rows:
        lines += ["BEGIN:VEVENT", f"UID:tekanote-{r['id']}@tekanote", f"DTSTAMP:{now}"]
        if "T" in r["due_at"]:
            start = datetime.fromisoformat(r["due_at"])
            end = start + timedelta(minutes=ENTRY_MINUTES)
            # Floating local time: the calendar app uses the user's own timezone
            lines += [f"DTSTART:{start:%Y%m%dT%H%M%S}", f"DTEND:{end:%Y%m%dT%H%M%S}"]
        else:
            day = date.fromisoformat(r["due_at"])
            lines += [f"DTSTART;VALUE=DATE:{day:%Y%m%d}", f"DTEND;VALUE=DATE:{day + timedelta(days=1):%Y%m%d}"]
        lines += [f"SUMMARY:{ics_escape(r['text'])}", f"CATEGORIES:{ics_escape(r['category'])}", "END:VEVENT"]
    lines.append("END:VCALENDAR")

    return ics_file(lines, filename)


def ics_file(lines, filename):
    return Response(
        "\r\n".join(lines) + "\r\n",
        mimetype="text/calendar",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


def ics_escape(value):
    return (value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
                 .replace("\r\n", "\\n").replace("\n", "\\n"))


# ---------- helpers ----------

def group_of(db, block_id):
    """Every row of one block shares a group_id, so any row id identifies the whole block."""
    if not block_id:
        return None
    row = db.execute("SELECT id, group_id FROM fixed_blocks WHERE id = ?", (block_id,)).fetchone()
    return (row["group_id"] or row["id"]) if row else None


def grouped_blocks(rows):
    """The rows of one block folded back into a single entry for the list."""
    groups = {}
    for row in rows:
        groups.setdefault(row["group_id"] or row["id"], []).append(row)

    out = []
    for group, days in groups.items():
        days = sorted(days, key=lambda r: int(r["weekdays"]))
        out.append({
            "id": group,
            "title": days[0]["title"],
            "kind": days[0]["kind"],
            "active_to": days[0]["active_to"],
            "when": [{"day": DAY_NAMES[int(d["weekdays"])],
                      "time": f"{clock(d['start_time'])}\u2013{clock(d['end_time'])}",
                      "note": d["note"] or ""} for d in days],
            "first_day": int(days[0]["weekdays"]),
        })
    return sorted(out, key=lambda b: (b["first_day"], b["title"]))


def grid_hours(blocks, cfg, span):
    """How much of the day the timetable draws.

    'all' is the whole waking day, wake-up to bedtime. 'fit' is only the hours the
    week actually uses, so a 8am-5pm timetable is not stretched over an empty evening;
    it also shows blocks that fall outside the waking day instead of clipping them.
    """
    wake = to_minutes(cfg["wake_time"]) // 60 * 60            # down to the hour
    bed = -(-to_minutes(cfg["bed_time"]) // 60) * 60          # up to the hour
    if bed <= wake:
        bed = 24 * 60
    if span == "all" or not blocks:
        return wake, bed

    start = min(to_minutes(b["start_time"]) for b in blocks) // 60 * 60
    end = -(-max(to_minutes(b["end_time"]) for b in blocks) // 60) * 60
    if end - start < 4 * 60:                                  # too thin a band to read
        end = min(start + 4 * 60, 24 * 60)
    return start, end


def timetable(blocks, cfg, span="fit"):
    """A Mon–Sun grid of half-hour rows, for showing the week at a glance."""
    day_start, day_end = grid_hours(blocks, cfg, span)
    today = date.today().isoformat()

    columns = []
    for weekday in range(7):
        placed = []
        for b in blocks:
            if str(weekday) not in b["weekdays"].split(","):
                continue
            start = max(to_minutes(b["start_time"]), day_start)
            end = min(to_minutes(b["end_time"]), day_end)
            if end <= start:
                continue  # falls entirely outside the waking hours being drawn
            placed.append({
                "id": b["id"],
                "title": b["title"],
                "kind": b["kind"],
                "note": b["note"] or "",
                "label": f"{clock(b['start_time'])}–{clock(b['end_time'])}",
                "row_start": (start - day_start) // 30 + 1,
                "row_end": -(-(end - day_start) // 30) + 1,
                "expired": bool(b["active_to"] and b["active_to"] < today),
                "short": end - start <= 60,
            })
        columns.append({"name": DAY_NAMES[weekday],
                        "is_today": weekday == date.today().weekday(),
                        "blocks": placed})

    return {
        "columns": columns,
        "grid_from": to_hhmm(day_start),
        "grid_to": to_hhmm(day_end % (24 * 60)),
        "slot_rows": (day_end - day_start) // 30,
        "hour_marks": [{"row": (m - day_start) // 30 + 1, "label": clock(to_hhmm(m))}
                       for m in range(day_start, day_end, 60)],
        "table_empty": not any(c["blocks"] for c in columns),
    }


def month_label(start, last):
    """The heading above the carousel; a week can straddle two months, or two years."""
    if start.month == last.month:
        return start.strftime("%B %Y")
    if start.year == last.year:
        return f"{start:%B} – {last:%B %Y}"
    return f"{start:%B %Y} – {last:%B %Y}"


def reminder_group(row):
    """Every open entry lands in exactly one section, most urgent first."""
    if row["important"]:
        return "important"
    if not row["due_at"]:
        return "undated"
    day = row["due_at"][:10]
    today = date.today().isoformat()
    if day < today:
        return "overdue"
    if day == today:
        return "today"
    if day <= (date.today() + timedelta(days=7)).isoformat():
        return "week"
    return "later"


def reminder_order(row):
    # Undated entries sort last within their section; newest first among themselves
    return (row["due_at"] is None, row["due_at"] or "", row["created_at"])


def when_label(due_at):
    if not due_at:
        return ""
    day = date.fromisoformat(due_at[:10])
    time = clock(due_at[11:16]) if "T" in due_at else ""
    delta = (day - date.today()).days
    if delta == 0:
        name = "Today"
    elif delta == 1:
        name = "Tomorrow"
    elif delta == -1:
        name = "Yesterday"
    elif -7 < delta < 7:
        name = day.strftime("%a")
    else:
        name = day.strftime("%b %d")
    return f"{name} {time}".strip()


def week_start(value):
    try:
        day = date.fromisoformat(value) if value else date.today()
    except ValueError:
        day = date.today()
    return day - timedelta(days=day.weekday())  # Monday


def entries_between(start, end):
    return get_db().execute(
        "SELECT * FROM entries WHERE due_at >= ? AND due_at < ? ORDER BY due_at",
        (start.isoformat(), end.isoformat()),
    ).fetchall()


def valid_due(value):
    try:
        if "T" in value:
            datetime.strptime(value, "%Y-%m-%dT%H:%M")
        else:
            date.fromisoformat(value)
        return True
    except ValueError:
        return False


def sleep_hours(slept_at, woke_at):
    minutes = (to_minutes(woke_at) - to_minutes(slept_at)) % (24 * 60)
    return round(minutes / 60, 1)


def human_length(minutes):
    hours, mins = divmod(minutes, 60)
    if hours and mins:
        return f"{hours}h {mins}m"
    return f"{hours}h" if hours else f"{mins}m"


app.jinja_env.filters["clock"] = clock

init_db()

if __name__ == "__main__":
    app.run(debug=True)
