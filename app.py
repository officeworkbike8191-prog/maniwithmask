import os
import sqlite3
from html import escape
from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path

import streamlit as st


MEMBERS = ("Chinna", "Palani", "Mathavan", "Mani", "Viji", "Siva", "Babu", "Sugumar", "Vicky", "Gnana")
DB = Path(os.environ.get("SABARIMALAI_DB", Path(__file__).with_name("trip.sqlite3")))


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
    return db


def money(paise):
    return f"₹{Decimal(paise) / 100:,.2f}"


def show_table(headers, rows):
    headings = "".join(f"<th>{escape(h)}</th>" for h in headers)
    body = []
    for row in rows:
        cells = "".join(f"<td>{escape(str(value))}</td>" for value in row)
        body.append(f"<tr>{cells}</tr>")
    st.html(f'<div style="overflow-x:auto"><table style="width:100%"><thead><tr>{headings}</tr>'
            f'</thead><tbody>{"".join(body)}</tbody></table></div>')


def save_entry(member, day, note, amount, original=None):
    paise = int((Decimal(str(amount)) * 100).quantize(Decimal("1")))
    if paise <= 0 or (member is None and not note.strip()):
        st.error("Enter a positive amount and give each expense a description.")
        return
    values = (member, day, note.strip(), paise)
    with closing(open_ledger()) as db, db:
        placeholder = "?" if isinstance(db, sqlite3.Connection) else "%s"
        if original is None:
            db.execute("INSERT INTO entries(member, day, note, paise) VALUES (?, ?, ?, ?)".replace("?", placeholder), values)
        else:
            changed = db.execute("""UPDATE entries SET member=?, day=?, note=?, paise=?, version=version+1
                                    WHERE id=? AND version=?""".replace("?", placeholder), (*values, original["id"], original["version"]))
            if changed.rowcount != 1:
                st.error("This entry was updated elsewhere. Refresh before editing.")
                return
    st.session_state.notice = "Entry saved."
    st.rerun()


st.set_page_config(page_title="Sabarimalai trip fund", page_icon="🪔")
# Streamlit loads top-level cloud secrets into the environment on first access.
if not os.environ.get("TRIP_DATABASE_URL"):
    try:
        st.secrets.get("TRIP_DATABASE_URL")
    except FileNotFoundError:
        pass
st.title("Sabarimalai trip fund")
st.caption("Swamiye Saranam Ayyappa · 10 members")
with closing(open_ledger()) as connection:
    entries = connection.execute("SELECT * FROM entries ORDER BY id DESC").fetchall()

paid = dict.fromkeys(MEMBERS, 0)
spent = 0
for entry in entries:
    if entry["member"] is None:
        spent += entry["paise"]
    else:
        paid[entry["member"]] += entry["paise"]
received = sum(paid.values())
for col, label, value in zip(st.columns(3), ["Total collected", "Total spent", "Cash balance"],
                             [received, spent, received - spent]):
    col.metric(label, money(value))
if "notice" in st.session_state:
    st.success(st.session_state.pop("notice"))

def payment_form():
    st.subheader("Record a payment")
    with st.form("payment", clear_on_submit=True):
        member = st.selectbox("Member", MEMBERS)
        a, b = st.columns(2)
        payment = a.number_input("Amount received (₹)", 0.0, 100000000.0, step=100.0)
        paid_on = b.date_input("Payment date")
        if st.form_submit_button("Add payment", type="primary"):
            save_entry(member, paid_on.isoformat(), "", payment)

def collections_page():
    st.subheader("Member collections")
    show_table(["Member", "Total paid"], ((name, money(value)) for name, value in paid.items()))

def expense_form():
    st.subheader("Record an expense")
    with st.form("expense", clear_on_submit=True):
        note = st.text_input("What was it for?", placeholder="e.g. Bus fare")
        a, b = st.columns(2)
        expense = a.number_input("Amount spent (₹)", 0.0, 100000000.0, step=100.0)
        spent_on = b.date_input("Expense date")
        if st.form_submit_button("Add expense", type="primary"):
            save_entry(None, spent_on.isoformat(), note, expense)

def spending_page():
    st.subheader("Spending history")
    show_table(["Description", "Amount", "Date"],
               ((e["note"], money(e["paise"]), e["day"] or "Undated")
                for e in entries if e["member"] is None))

def history_page():
    st.subheader("Transaction history")
    show_table(["Entry", "Date", "Type", "Member", "Amount", "Description"],
               ((e["id"], e["day"] or "Undated", "Payment" if e["member"] else "Expense",
                 e["member"] or "—", money(e["paise"]), e["note"]) for e in entries))
    st.subheader("Edit an entry")
    by_id = {e["id"]: e for e in entries}
    def entry_label(key):
        row = by_id[key]
        return f"#{key} · {row['member'] or row['note']} · {money(row['paise'])}"

    selected = by_id[st.selectbox("Entry to edit", list(by_id), format_func=entry_label)]
    with st.form(f"edit_{selected['id']}_{selected['version']}"):
        owner = None
        if selected["member"]:
            owner = st.selectbox("Paid by", MEMBERS, index=MEMBERS.index(selected["member"]))
        corrected = st.number_input("Corrected amount (₹)", 0.0, 100000000.0, selected["paise"] / 100, step=1.0)
        day = st.date_input("Transaction date", date.fromisoformat(selected["day"]) if selected["day"] else None)
        memo = st.text_input("Description", value=selected["note"])
        if st.form_submit_button("Save correction"):
            save_entry(owner, day.isoformat() if day else None, memo, corrected, selected)


def admin_page():
    st.subheader("Trip administrator")
    payment, expense, corrections = st.tabs(["Add payment", "Add expense", "Edit entries"])
    with payment:
        payment_form()
    with expense:
        expense_form()
    with corrections:
        history_page()


collections = st.Page(collections_page, title="Collections", default=True)
spending = st.Page(spending_page, title="Spending", url_path="spending")
admin = st.Page(admin_page, title="Admin", url_path="adminmani")
page = st.navigation([collections, spending, admin], position="hidden")
if page.url_path != admin.url_path:
    left, right = st.columns(2)
    left.page_link(collections, label="Collections")
    right.page_link(spending, label="Spending")
page.run()
