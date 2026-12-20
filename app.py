import os
import sqlite3
import csv
import io
from datetime import date
from flask import Flask, render_template, request, redirect, url_for, flash, Response

app = Flask(__name__)
app.secret_key = "change-this-secret"
DB_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "expenses.db")


def get_conn():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_conn() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            type TEXT NOT NULL CHECK (type IN ('income','expense')),
            category TEXT NOT NULL,
            amount REAL NOT NULL CHECK (amount > 0),
            description TEXT,
            tx_date TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS budgets (
            category TEXT PRIMARY KEY,
            monthly_limit REAL NOT NULL CHECK (monthly_limit > 0)
        );
        """)


def query(sql, params=(), one=False):
    conn = get_conn()
    try:
        with conn:
            cur = conn.execute(sql, params)
            rows = cur.fetchall()
        return (rows[0] if rows else None) if one else rows
    finally:
        conn.close()


@app.route("/")
def index():
    month = request.args.get("month", date.today().strftime("%Y-%m"))

    txs = query("""SELECT * FROM transactions
                   WHERE strftime('%Y-%m', tx_date) = ?
                   ORDER BY tx_date DESC, id DESC""", (month,))

    totals = query("""SELECT
        COALESCE(SUM(CASE WHEN type='income' THEN amount END), 0) AS income,
        COALESCE(SUM(CASE WHEN type='expense' THEN amount END), 0) AS expense
        FROM transactions WHERE strftime('%Y-%m', tx_date) = ?""",
        (month,), one=True)

    rows = query("""SELECT b.category, b.monthly_limit,
                    COALESCE(SUM(t.amount), 0) AS spent
                    FROM budgets b
                    LEFT JOIN transactions t
                      ON t.category = b.category AND t.type = 'expense'
                     AND strftime('%Y-%m', t.tx_date) = ?
                    GROUP BY b.category, b.monthly_limit
                    ORDER BY b.category""", (month,))

    budgets = []
    for r in rows:
        b = dict(r)
        b["pct"] = min(100, round(b["spent"] / b["monthly_limit"] * 100))
        b["over"] = b["spent"] > b["monthly_limit"]
        budgets.append(b)

        cats = query("""SELECT category, SUM(amount) AS total FROM transactions
                    WHERE type='expense' AND strftime('%Y-%m', tx_date) = ?
                    GROUP BY category ORDER BY total DESC""", (month,))
    labels = [c["category"] for c in cats]
    values = [c["total"] for c in cats]

    balance = totals["income"] - totals["expense"]
    return render_template("index.html", txs=txs, totals=totals,
                           balance=balance, budgets=budgets, month=month,
                           today=date.today().isoformat(),
                           labels=labels, values=values)


@app.route("/add", methods=["POST"])
def add():
    f = request.form
    try:
        amount = float(f["amount"])
        if amount <= 0:
            raise ValueError
    except ValueError:
        flash("Enter a valid amount greater than 0.")
        return redirect(url_for("index"))

    query("""INSERT INTO transactions (type, category, amount, description, tx_date)
             VALUES (?, ?, ?, ?, ?)""",
          (f["type"], f["category"].strip().title(), amount,
           f.get("description", "").strip(), f["tx_date"]))
    flash("Transaction added.")
    return redirect(url_for("index"))


@app.route("/delete/<int:tx_id>", methods=["POST"])
def delete(tx_id):
    query("DELETE FROM transactions WHERE id = ?", (tx_id,))
    flash("Transaction deleted.")
    return redirect(url_for("index"))


@app.route("/budget", methods=["POST"])
def set_budget():
    f = request.form
    try:
        limit = float(f["monthly_limit"])
        if limit <= 0:
            raise ValueError
    except ValueError:
        flash("Enter a valid budget limit.")
        return redirect(url_for("index"))

    query("""INSERT INTO budgets (category, monthly_limit) VALUES (?, ?)
             ON CONFLICT(category) DO UPDATE SET monthly_limit = excluded.monthly_limit""",
          (f["category"].strip().title(), limit))
    flash("Budget saved.")
    return redirect(url_for("index"))

@app.route("/export")
def export():
    month = request.args.get("month", date.today().strftime("%Y-%m"))
    rows = query("""SELECT tx_date, type, category, description, amount
                    FROM transactions WHERE strftime('%Y-%m', tx_date) = ?
                    ORDER BY tx_date""", (month,))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Date", "Type", "Category", "Description", "Amount"])
    for r in rows:
        w.writerow([r["tx_date"], r["type"], r["category"], r["description"], r["amount"]])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=transactions_{month}.csv"})
init_db()

if __name__ == "__main__":
    app.run(debug=True)