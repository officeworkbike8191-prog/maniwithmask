import os
import csv
import io
import tempfile
import sqlite3
import hashlib
import json
from html import escape
from contextlib import closing, contextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path

import streamlit as st


MEMBERS = ("Chinna", "Palani", "Mathavan", "Mani", "Viji", "Siva", "Babu", "Sugumar", "Vicky", "Gnana")
DB = Path(os.environ.get("SABARIMALAI_DB", Path(__file__).with_name("trip.sqlite3")))


def execute(db, sql, params):
    if not isinstance(db, sqlite3.Connection):
        sql = sql.replace("?", "%s")
    return db.execute(sql, params)


def migrate_members(db):
    db.execute("""CREATE TABLE members (name TEXT PRIMARY KEY, name_key TEXT UNIQUE NOT NULL,
                  active INTEGER NOT NULL DEFAULT 1, sort_order INTEGER NOT NULL)""")
    for index, name in enumerate(MEMBERS):
        execute(db, "INSERT INTO members(name,name_key,sort_order) VALUES (?,?,?)",
                (name, name.casefold(), index))
    db.execute("ALTER TABLE entries ADD COLUMN removed INTEGER NOT NULL DEFAULT 0")


def refresh_dates_csv(db):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("entry_id", "date"))
    for entry in db.execute("SELECT id, day FROM entries WHERE removed=0 ORDER BY id"):
        writer.writerow((entry["id"], entry["day"]))
    execute(db, """INSERT INTO trip_files(name, contents) VALUES ('transaction-dates.csv', ?)
                   ON CONFLICT(name) DO UPDATE SET contents=excluded.contents""", (output.getvalue(),))


def migrate_dates(db):
    db.execute("CREATE TABLE trip_files(name TEXT PRIMARY KEY, contents TEXT NOT NULL)")
    refresh_dates_csv(db)


def read_dates_csv(db):
    return db.execute("SELECT contents FROM trip_files WHERE name='transaction-dates.csv'").fetchone()["contents"]


def sync_local_dates_file(db):
    # The committed CSV in SQLite can recreate this copy after an interrupted write.
    path = DB.with_name(DB.stem + "-dates.csv")
    data = read_dates_csv(db).encode("utf-8")
    if path.exists() and path.read_bytes() == data:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temp.write(data)
    try:
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def open_ledger():
    if os.environ.get("TRIP_DATABASE_URL"):
        import psycopg
        from psycopg.rows import dict_row

        db = psycopg.connect(os.environ["TRIP_DATABASE_URL"], row_factory=dict_row)
        with db.transaction():
            db.execute("SELECT pg_advisory_xact_lock(716093255)")
            db.execute("""CREATE TABLE IF NOT EXISTS trip_schema (
                version INTEGER PRIMARY KEY)""")
            if not db.execute("SELECT version FROM trip_schema WHERE version=2").fetchone():
                db.execute("""CREATE TABLE entries (id BIGSERIAL PRIMARY KEY, member TEXT,
                    day TEXT, note TEXT NOT NULL, paise BIGINT NOT NULL CHECK(paise > 0),
                    version INTEGER DEFAULT 1)""")
                db.execute("""INSERT INTO entries(member, note, paise) VALUES
                    ('Palani', 'Opening payment', 800000), ('Siva', 'Opening payment', 400000),
                    (NULL, 'Travels (van) advance', 200000)""")
                db.execute("INSERT INTO trip_schema VALUES (2)")
            if not db.execute("SELECT version FROM trip_schema WHERE version=3").fetchone():
                migrate_members(db)
                db.execute("INSERT INTO trip_schema VALUES (3)")
            if not db.execute("SELECT version FROM trip_schema WHERE version=4").fetchone():
                migrate_dates(db)
                db.execute("INSERT INTO trip_schema VALUES (4)")
        return db
    db = sqlite3.connect(DB, timeout=10)
    db.row_factory = sqlite3.Row
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA user_version").fetchone()[0] == 0:
            db.execute("""CREATE TABLE entries (
                id INTEGER PRIMARY KEY, member TEXT, day TEXT, note TEXT NOT NULL,
                paise INTEGER NOT NULL CHECK(paise > 0), version INTEGER DEFAULT 1
            )""")
            db.executemany("INSERT INTO entries(member, note, paise) VALUES (?, 'Opening payment', ?)",
                           [("Palani", 800000), ("Siva", 400000)])
            db.execute("PRAGMA user_version = 1")
        if db.execute("PRAGMA user_version").fetchone()[0] == 1:
            db.execute("INSERT INTO entries(note, paise) VALUES ('Travels (van) advance', 200000)")
            db.execute("PRAGMA user_version = 2")
        if db.execute("PRAGMA user_version").fetchone()[0] == 2:
            migrate_members(db)
            db.execute("PRAGMA user_version = 3")
        if db.execute("PRAGMA user_version").fetchone()[0] == 3:
            migrate_dates(db)
            db.execute("PRAGMA user_version = 4")
        sync_local_dates_file(db)
    return db


def money(paise):
    return f"₹{Decimal(paise) / 100:,.2f}"


@contextmanager
def ledger_write():
    with closing(open_ledger()) as db, db:
        if isinstance(db, sqlite3.Connection):
            db.execute("BEGIN IMMEDIATE")
        else:
            db.execute("SELECT pg_advisory_xact_lock(716093255)")
        yield db


# Used inside the write transaction too, so an old open form cannot change
# a payment after its owner has been removed.
EDITABLE = """removed=0 AND (member IS NULL OR EXISTS
              (SELECT 1 FROM members WHERE name=entries.member AND active=1))"""


def show_table(headers, rows):
    headings = "".join(f"<th>{escape(h)}</th>" for h in headers)
    body = []
    for row in rows:
        cells = "".join(f"<td>{escape(str(value))}</td>" for value in row)
        body.append(f"<tr>{cells}</tr>")
    st.html(f'<div style="overflow-x:auto"><table style="width:100%"><thead><tr>{headings}</tr>'
            f'</thead><tbody>{"".join(body)}</tbody></table></div>')


def save_entry(member, day, note, amount, original=None):
    if not day:
        st.error("Choose the transaction date before saving.")
        return
    paise = int((Decimal(str(amount)) * 100).quantize(Decimal("1")))
    if paise <= 0 or (member is None and not note.strip()):
        st.error("Enter a positive amount and give each expense a description.")
        return
    values = (member, day, note.strip(), paise)
    with ledger_write() as db:
        if member:
            if not execute(db, "SELECT 1 FROM members WHERE name=? AND active=1", (member,)).fetchone():
                st.error("Choose an active member.")
                return
        if original is None:
            execute(db, "INSERT INTO entries(member, day, note, paise) VALUES (?, ?, ?, ?)", values)
        else:
            changed = execute(db, f"""UPDATE entries SET member=?, day=?, note=?, paise=?, version=version+1
                                    WHERE id=? AND version=? AND {EDITABLE}""", (*values, original["id"], original["version"]))
            if changed.rowcount != 1:
                st.error("This entry was updated elsewhere. Refresh before editing.")
                return
        refresh_dates_csv(db)
    st.session_state.notice = "Entry saved."
    st.rerun()


st.set_page_config(page_title="Sabarimalai trip fund", page_icon="🪔")
# Streamlit loads top-level cloud secrets into the environment on first access.
if not os.environ.get("TRIP_DATABASE_URL"):
    try:
        st.secrets.get("TRIP_DATABASE_URL")
    except FileNotFoundError:
        pass
st.image(str(Path(__file__).with_name("trip-header.png")), width="stretch")
st.title(":orange[Sabarimalai] :red[trip] :violet[fund]")
with closing(open_ledger()) as connection:
    connection.execute("BEGIN" if isinstance(connection, sqlite3.Connection)
                       else "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
    active_members = [row["name"] for row in connection.execute(
        "SELECT name FROM members WHERE active=1 ORDER BY sort_order, name")]
    date_file = read_dates_csv(connection)
    dates = {int(row["entry_id"]): row["date"] for row in csv.DictReader(io.StringIO(date_file))}
    entries = [dict(row, day=dates[row["id"]]) for row in connection.execute(
        "SELECT * FROM entries WHERE removed=0 ORDER BY id DESC")]

# Streamlit submits select-box positions. Discard submissions from an older
# roster so that a shifted position cannot charge or remove a different person.
roster_key = hashlib.sha256(json.dumps(active_members).encode()).hexdigest()
st.caption(f"Swamiye Saranam Ayyappa · {len(active_members)} members")
paid = dict.fromkeys(active_members, 0)
spent = 0
for entry in entries:
    if entry["member"] is None:
        spent += entry["paise"]
    else:
        name = entry["member"]
        paid[name] = paid.get(name, 0) + entry["paise"]
received = sum(paid.values())
for col, label, value in zip(st.columns(3), ["Total collected", "Total spent", "Cash balance"],
                             [received, spent, received - spent]):
    col.metric(label, money(value))
if "notice" in st.session_state:
    st.success(st.session_state.pop("notice"))

def payment_form():
    st.subheader("Record a payment")
    if not active_members:
        st.info("Add a member before recording a payment.")
        return
    with st.form(f"payment_{roster_key}", clear_on_submit=True):
        member = st.selectbox("Member", active_members)
        a, b = st.columns(2)
        payment = a.number_input("Amount received (₹)", 0.0, 100000000.0, step=100.0)
        paid_on = b.date_input("Payment date")
        if st.form_submit_button("Add payment", type="primary"):
            save_entry(member, paid_on.isoformat() if paid_on else None, "", payment)

def collections_page():
    st.subheader("Member collections")
    show_table(["Member", "Total paid"], ((name, money(paid[name])) for name in active_members))
    past_payments = received - sum(paid[name] for name in active_members)
    if past_payments:
        st.caption(f"Total collected includes {money(past_payments)} received from former members.")
    st.subheader("Payment history")
    show_table(["Date", "Member", "Amount"], ((e["day"] or "Undated", e["member"], money(e["paise"]))
               for e in entries if e["member"] in active_members))

def expense_form():
    st.subheader("Record an expense")
    with st.form("expense", clear_on_submit=True):
        note = st.text_input("What was it for?", placeholder="e.g. Bus fare")
        a, b = st.columns(2)
        expense = a.number_input("Amount spent (₹)", 0.0, 100000000.0, step=100.0)
        spent_on = b.date_input("Expense date")
        if st.form_submit_button("Add expense", type="primary"):
            save_entry(None, spent_on.isoformat() if spent_on else None, note, expense)

def spending_page():
    st.subheader("Spending history")
    show_table(["Description", "Amount", "Date"],
               ((e["note"], money(e["paise"]), e["day"] or "Undated")
                for e in entries if e["member"] is None))

def history_page():
    st.subheader("Transaction history")
    editable = [e for e in entries if e["member"] is None or e["member"] in active_members]
    if not editable:
        st.info("No active member payments or trip expenses to edit.")
        return
    show_table(["Entry", "Date", "Type", "Member", "Amount", "Description"],
               ((e["id"], e["day"] or "Undated", "Payment" if e["member"] else "Expense",
                 e["member"] or "—", money(e["paise"]), e["note"]) for e in editable))
    st.subheader("Edit an entry")
    by_id = {e["id"]: e for e in editable}
    def entry_label(key):
        row = by_id[key]
        return f"#{key} · {row['member'] or row['note']} · {money(row['paise'])}"

    selected = by_id[st.selectbox("Entry to edit", list(by_id), format_func=entry_label)]
    with st.form(f"edit_{selected['id']}_{selected['version']}_{roster_key}"):
        owner = None
        if selected["member"]:
            owner = st.selectbox("Paid by", active_members, index=active_members.index(selected["member"]))
        corrected = st.number_input("Corrected amount (₹)", 0.0, 100000000.0, selected["paise"] / 100, step=1.0)
        day = st.date_input("Transaction date", date.fromisoformat(selected["day"]) if selected["day"] else None)
        memo = st.text_input("Description", value=selected["note"])
        if st.form_submit_button("Save correction"):
            save_entry(owner, day.isoformat() if day else None, memo, corrected, selected)
    with st.form(f"remove_{selected['id']}_{selected['version']}"):
        confirm = st.checkbox(f"Remove {entry_label(selected['id'])} from the totals")
        if st.form_submit_button("Remove entry"):
            if not confirm:
                st.error("Tick the checkbox to confirm this removal.")
                return
            with ledger_write() as db:
                changed = execute(db, f"""UPDATE entries SET removed=1, version=version+1
                               WHERE id=? AND version=? AND {EDITABLE}""", (selected["id"], selected["version"]))
                if changed.rowcount:
                    refresh_dates_csv(db)
            st.session_state.notice = "Entry removed." if changed.rowcount else "Entry changed. Check the history."
            st.rerun()


def manage_members():
    with st.form("add_member", clear_on_submit=True):
        name = " ".join(st.text_input("Member name", max_chars=80).split())
        if st.form_submit_button("Add member"):
            if not name:
                st.error("Enter a member name.")
                return
            with ledger_write() as db:
                result = execute(db, """INSERT INTO members(name, name_key, sort_order)
                    VALUES (?, ?, (SELECT COALESCE(MAX(sort_order), -1)+1 FROM members))
                    ON CONFLICT(name_key) DO UPDATE SET active=1 WHERE members.active=0""",
                    (name, name.casefold()))
            st.session_state.notice = "Member added." if result.rowcount else "Member is already on the list."
            st.rerun()
    if active_members:
        with st.form(f"remove_member_{roster_key}"):
            name = st.selectbox("Member to remove", active_members, index=None)
            st.caption("Past payments stay in the totals. Add the same name again to restore the member.")
            if st.form_submit_button("Remove member") and name:
                with ledger_write() as db:
                    changed = execute(db, "UPDATE members SET active=0 WHERE name=? AND active=1", (name,))
                    if changed.rowcount:
                        execute(db, "UPDATE entries SET version=version+1 WHERE member=? AND removed=0", (name,))
                st.session_state.notice = "Member removed from the active list."
                st.rerun()


def admin_page():
    st.subheader("Trip administrator")
    st.download_button("Download transaction dates (CSV)", date_file, "transaction-dates.csv", "text/csv")
    payment, expense, corrections, members = st.tabs(["Add payment", "Add expense", "Edit entries", "Members"])
    with payment:
        payment_form()
    with expense:
        expense_form()
    with corrections:
        history_page()
    with members:
        manage_members()


collections = st.Page(collections_page, title="Collections", default=True)
spending = st.Page(spending_page, title="Spending", url_path="spending")
admin = st.Page(admin_page, title="Admin", url_path="adminmani")
page = st.navigation([collections, spending, admin], position="hidden")
if page.url_path != admin.url_path:
    st.html("""
        <style>
        .st-key-collections_current, .st-key-collections_link {
            --ink: #185943; --tint: #e2f2e9;
        }
        .st-key-spending_current, .st-key-spending_link {
            --ink: #803a21; --tint: #fae9dc;
        }
        :is(.st-key-collections_current, .st-key-spending_current,
            .st-key-collections_link, .st-key-spending_link) {
            background: var(--tint);
            color: var(--ink);
            border: 1px solid var(--ink);
            border-radius: 0.75rem;
            overflow: hidden;
        }
        :is(.st-key-collections_current, .st-key-spending_current) {
            background: var(--ink);
            color: white;
        }
        :is(.st-key-collections_current, .st-key-spending_current,
            .st-key-collections_link, .st-key-spending_link) [data-testid="stPageLink"] :is(a, p, span) {
            color: inherit;
            background: transparent;
            font-weight: 700;
            font-size: 1.1rem;
        }
        [class*="st-key-collections_"] a, [class*="st-key-spending_"] a {
            min-height: 3rem;
            justify-content: center;
        }
        [class*="st-key-collections_"] a:focus-visible, [class*="st-key-spending_"] a:focus-visible {
            outline: 2px solid currentColor;
            outline-offset: -4px;
        }
        </style>
    """)
    left, right = st.columns(2)
    for column, destination in ((left, collections), (right, spending)):
        state = "current" if page.url_path == destination.url_path else "link"
        with column.container(key=f"{destination.title.lower()}_{state}"):
            st.page_link(destination, label=destination.title, width="stretch")
page.run()
