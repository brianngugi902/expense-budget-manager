import os
import re
import sqlite3
import csv
import io
from datetime import date
from functools import wraps
from flask import (Flask, render_template, request, redirect, url_for,
                   flash, Response, session)
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-only-key-change-on-server")
DB_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "expenses.db")


def get_conn():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_conn() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            type TEXT NOT NULL CHECK (type IN ('income','expense')),
            category TEXT NOT NULL,
            amount REAL NOT NULL CHECK (amount > 0),
            description TEXT,
            tx_date TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS budgets (
            user_id INTEGER NOT NULL,
            category TEXT NOT NULL,
            monthly_limit REAL NOT NULL CHECK (monthly_limit > 0),
            PRIMARY KEY (user_id, category)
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


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


@app.route("/register", methods=["GET", "POST"])
def register():
    if "user_id" in session:
        return redirect(url_for("index"))
    if request.method == "POST":
        username = request.form["username"].strip().lower()
        password = request.form["password"]
        confirm = request.form["confirm"]
        if not re.fullmatch(r"[a-z0-9_]{3,30}", username):
            flash("Username must be 3-30 letters, numbers or underscores.")
        elif len(password) < 6:
            flash("Password must be at least 6 characters.")
        elif password != confirm:
            flash("Passwords do not match.")
        else:
            try:
                query("INSERT INTO users (username, password_hash) VALUES (?, ?)",
                      (username, generate_password_hash(password)))
                flash("Account created. Please log in.")
                return redirect(url_for("login"))
            except sqlite3.IntegrityError:
                flash("That username is already taken.")
    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if "user_id" in session:
        return redirect(url_for("index"))
    if request.method == "POST":
        username = request.form["username"].strip().lower()
        user = query("SELECT * FROM users WHERE username = ?", (username,), one=True)
        if user and check_password_hash(user["password_hash"], request.form["password"]):
            session.clear()
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            return redirect(url_for("index"))
        flash("Wrong username or password.")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.")
    return redirect(url_for("login"))


@app.route("/")
@login_required
def index():
    uid = session["user_id"]
    month = request.args.get("month", date.today().strftime("%Y-%m"))

    txs = query("""SELECT * FROM transactions
                   WHERE user_id = ? AND strftime('%Y-%m', tx_date) = ?
                   ORDER BY tx_date DESC, id DESC""", (uid, month))

    totals = query("""SELECT
        COALESCE(SUM(CASE WHEN type='income' THEN amount END), 0) AS income,
        COALESCE(SUM(CASE WHEN type='expense' THEN amount END), 0) AS expense
        FROM transactions
        WHERE user_id = ? AND strftime('%Y-%m', tx_date) = ?""",
        (uid, month), one=True)

    rows = query("""SELECT b.category, b.monthly_limit,
                    COALESCE(SUM(t.amount), 0) AS spent
                    FROM budgets b
                    LEFT JOIN transactions t
                      ON t.category = b.category AND t.type = 'expense'
                     AND t.user_id = b.user_id
                     AND strftime('%Y-%m', t.tx_date) = ?
                    WHERE b.user_id = ?
                    GROUP BY b.category, b.monthly_limit
                    ORDER BY b.category""", (month, uid))

    budgets = []
    for r in rows:
        b = dict(r)
        b["pct"] = min(100, round(b["spent"] / b["monthly_limit"] * 100))
        b["over"] = b["spent"] > b["monthly_limit"]
        budgets.append(b)

    cats = query("""SELECT category, SUM(amount) AS total FROM transactions
                    WHERE user_id = ? AND type='expense'
                      AND strftime('%Y-%m', tx_date) = ?
                    GROUP BY category ORDER BY total DESC""", (uid, month))
    labels = [c["category"] for c in cats]
    values = [c["total"] for c in cats]

    balance = totals["income"] - totals["expense"]
    return render_template("index.html", txs=txs, totals=totals,
                           balance=balance, budgets=budgets, month=month,
                           today=date.today().isoformat(),
                           labels=labels, values=values,
                           username=session["username"])


@app.route("/add", methods=["POST"])
@login_required
def add():
    f = request.form
    try:
        amount = float(f["amount"])
        if amount <= 0:
            raise ValueError
    except ValueError:
        flash("Enter a valid amount greater than 0.")
        return redirect(url_for("index"))

    query("""INSERT INTO transactions
             (user_id, type, category, amount, description, tx_date)
             VALUES (?, ?, ?, ?, ?, ?)""",
          (session["user_id"], f["type"], f["category"].strip().title(), amount,
           f.get("description", "").strip(), f["tx_date"]))
    flash("Transaction added.")
    return redirect(url_for("index"))


@app.route("/delete/<int:tx_id>", methods=["POST"])
@login_required
def delete(tx_id):
    query("DELETE FROM transactions WHERE id = ? AND user_id = ?",
          (tx_id, session["user_id"]))
    flash("Transaction deleted.")
    return redirect(url_for("index"))


@app.route("/budget", methods=["POST"])
@login_required
def set_budget():
    f = request.form
    try:
        limit = float(f["monthly_limit"])
        if limit <= 0:
            raise ValueError
    except ValueError:
        flash("Enter a valid budget limit.")
        return redirect(url_for("index"))

    query("""INSERT INTO budgets (user_id, category, monthly_limit) VALUES (?, ?, ?)
             ON CONFLICT(user_id, category)
             DO UPDATE SET monthly_limit = excluded.monthly_limit""",
          (session["user_id"], f["category"].strip().title(), limit))
    flash("Budget saved.")
    return redirect(url_for("index"))


@app.route("/export")
@login_required
def export():
    month = request.args.get("month", date.today().strftime("%Y-%m"))
    rows = query("""SELECT tx_date, type, category, description, amount
                    FROM transactions
                    WHERE user_id = ? AND strftime('%Y-%m', tx_date) = ?
                    ORDER BY tx_date""", (session["user_id"], month))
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