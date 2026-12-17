import csv
import os
import re
import secrets
import sqlite3
import unicodedata
from collections import defaultdict
from contextlib import contextmanager
from functools import wraps
from hmac import compare_digest
from io import BytesIO, StringIO
from pathlib import Path

import psycopg
import click
from dotenv import load_dotenv
from flask import Flask, Response, abort, flash, g, jsonify, redirect, render_template, request, session, url_for
from PIL import Image, ImageOps, UnidentifiedImageError
from werkzeug.security import check_password_hash, generate_password_hash

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
    MAX_CONTENT_LENGTH=5 * 1024 * 1024 + 32_768,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE") == "1",
)
LOGIN_PATTERN = re.compile(r"[a-z0-9_.-]{3,32}")
MIN_AGE = 16
MAX_AGE = 120
PHOTO_LIMIT = 5 * 1024 * 1024
REPORT_CATEGORIES = ("Жол мәселелері", "Жарықтандыру", "Қоқыс", "Басқа")
REPORT_STATUSES = ("Тіркелді", "Қаралуда", "Шешілді")
DUMMY_HASH = generate_password_hash(secrets.token_hex(32))


def accounts():
    return psycopg.connect(os.environ["DATABASE_URL"])


def address_key(address):
    normalized = unicodedata.normalize("NFKC", address).casefold()
    return " ".join(re.findall(r"[^\W_]+", normalized))


@contextmanager
def report_db():
    db = sqlite3.connect(ROOT / "qala.db")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.create_function("address_key", 1, address_key, deterministic=True)
    try:
        with db:
            yield db
    finally:
        db.close()


@app.cli.command("init-db")
def init_db():
    """Create the PostgreSQL users table."""
    with accounts() as db:
        db.execute((ROOT / "schema.sql").read_text(encoding="utf-8"))
    print("PostgreSQL: users кестесі дайын.")


@app.cli.command("set-role")
@click.argument("login")
@click.argument("role", type=click.Choice(["resident", "admin", "worker"]))
def set_role(login, role):
    """Set the role of an existing account."""
    with accounts() as db:
        user = db.execute(
            "UPDATE users SET role = %s WHERE login = %s RETURNING login",
            (role, login.lower()),
        ).fetchone()
    if not user:
        raise click.ClickException("Пайдаланушы табылмады.")
    click.echo(f"{user[0]}: {role}")


with report_db() as db:
    db.execute("BEGIN IMMEDIATE")
    db.execute("""
        CREATE TABLE IF NOT EXISTS reports (
            id INTEGER PRIMARY KEY,
            title TEXT NOT NULL,
            category TEXT NOT NULL,
            address TEXT NOT NULL,
            description TEXT NOT NULL,
            status TEXT DEFAULT 'Тіркелді'
        )
    """)
    columns = {row["name"] for row in db.execute("PRAGMA table_info(reports)")}
    if "photo" not in columns:
        db.execute("ALTER TABLE reports ADD COLUMN photo BLOB")
    if "owner_id" not in columns:
        db.execute("ALTER TABLE reports ADD COLUMN owner_id INTEGER")
    if "latitude" not in columns:
        db.execute("ALTER TABLE reports ADD COLUMN latitude REAL")
    if "longitude" not in columns:
        db.execute("ALTER TABLE reports ADD COLUMN longitude REAL")
    if "assignee_id" not in columns:
        db.execute("ALTER TABLE reports ADD COLUMN assignee_id INTEGER")
    if "completion_photo" not in columns:
        db.execute("ALTER TABLE reports ADD COLUMN completion_photo BLOB")
    db.execute("""
        CREATE TABLE IF NOT EXISTS report_support (
            report_id INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL,
            PRIMARY KEY (report_id, user_id)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS report_history (
            id INTEGER PRIMARY KEY,
            report_id INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
            previous_status TEXT,
            new_status TEXT NOT NULL,
            changed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)


    db.execute("""
        CREATE TABLE IF NOT EXISTS report_follows (
            user_id INTEGER NOT NULL,
            report_id INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
            seen_event INTEGER NOT NULL,
            PRIMARY KEY (user_id, report_id)
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS report_history_report ON report_history(report_id, id)")


@app.context_processor
def security_context():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(32)
    return {"csrf_token": session["csrf"]}


@app.errorhandler(413)
def request_too_large(_error):
    return "Жүктелетін файл тым үлкен. Фото көлемі 5 МБ-тан аспауы керек.", 413


@app.errorhandler(psycopg.OperationalError)
def accounts_unavailable(_error):
    app.logger.warning("PostgreSQL account database operation failed.")
    return render_template("accounts-unavailable.html"), 503


@app.before_request
def verify_form():
    if request.method == "POST":
        expected = session.get("csrf")
        submitted = request.form.get("csrf_token", "").encode()
        if not expected or not compare_digest(expected.encode(), submitted):
            abort(400)


def signed_in(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        with accounts() as db:
            user = db.execute("SELECT role FROM users WHERE id = %s", (session["user_id"],)).fetchone()
        if not user:
            session.clear()
            return redirect(url_for("login"))
        g.role = user[0]
        return view(*args, **kwargs)
    return wrapped


def require_role(*roles):
    if g.role not in roles:
        abort(403)


@app.route("/login", methods=["GET", "POST"], endpoint="login")
@app.route("/register", methods=["GET", "POST"], endpoint="register")
def auth():
    registering = request.endpoint == "register"
    if "user_id" in session:
        return redirect(url_for("home"))
    login = ""
    phone = ""
    age_text = ""
    error = ""
    if request.method == "POST":
        login = request.form.get("login", "").strip()
        password = request.form.get("password", "")
        confirmation = request.form.get("confirmation", "")
        normalized = login.lower()
        phone = request.form.get("phone", "").strip()
        age_text = request.form.get("age", "").strip()
        age = int(age_text) if re.fullmatch(r"[0-9]{1,3}", age_text) else 0
        phone_number = re.sub(r"[ ()-]", "", phone)
        if re.fullmatch(r"8[0-9]{10}", phone_number):
            phone_number = "+7" + phone_number[1:]
        if not login or not password.strip() or (registering and not confirmation.strip()):
            error = "Барлық өрісті толтырыңыз."
        elif registering and not LOGIN_PATTERN.fullmatch(normalized):
            error = "Логин 3–32 таңбадан тұруы керек. Латын әріптерін, сандарды немесе . _ - таңбаларын қолданыңыз."
        elif registering and not 8 <= len(password) <= 128:
            error = "Құпиясөз 8–128 таңбадан тұруы керек."
        elif registering and password != confirmation:
            error = "Құпиясөздер сәйкес келмейді."
        elif registering and not MIN_AGE <= age <= MAX_AGE:
            error = f"Тіркелу үшін жасыңыз {MIN_AGE}–{MAX_AGE} аралығында болуы керек."
        elif registering and not re.fullmatch(r"\+7[0-9]{10}", phone_number):
            error = "Телефон нөмірін +7 700 123 45 67 форматында енгізіңіз."
        elif registering:
            password_hash = generate_password_hash(password)
            with accounts() as db:
                created = db.execute(
                    "INSERT INTO users (login, password_hash, age, phone) VALUES (%s, %s, %s, %s) "
                    "ON CONFLICT (login) DO NOTHING RETURNING id",
                    (normalized, password_hash, age, phone_number),
                ).fetchone()
            if created:
                flash("Тіркелу сәтті аяқталды. Енді жүйеге кіріңіз.")
                return redirect(url_for("login"))
            error = "Бұл логин тіркелген. Басқа логин таңдаңыз."
        elif len(password) <= 128 and LOGIN_PATTERN.fullmatch(normalized):
            with accounts() as db:
                user = db.execute(
                    "SELECT id, login, password_hash FROM users WHERE login = %s",
                    (normalized,),
                ).fetchone()
            valid_password = check_password_hash(user[2] if user else DUMMY_HASH, password)
            if user and valid_password:
                session.clear()
                session.update(user_id=user[0], login=user[1])
                return redirect(url_for("home"))
        if not error:
            error = "Логин немесе құпиясөз қате."
    return render_template(
        "auth.html", registering=registering, login=login, error=error,
        phone=phone, age=age_text, min_age=MIN_AGE, max_age=MAX_AGE,
    )


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.get("/")
@signed_in
def home():
    if g.role == "worker":
        return redirect(url_for("assignments"))
    if g.role == "admin":
        return redirect(url_for("reports"))
    with report_db() as db:
        rows = db.execute("SELECT status FROM reports").fetchall()
    done = sum(row["status"] == "Шешілді" for row in rows)
    return render_template("home.html", rows=rows, done=done)


@app.get("/map")
@signed_in
def report_map():
    require_role("resident", "admin")
    selected_status = request.args.get("status", "")
    selected_category = request.args.get("category", "")
    if selected_status and selected_status not in REPORT_STATUSES:
        abort(400, description="Карта сүзгісі үшін тізімдегі күйді таңдаңыз.")
    if selected_category and selected_category not in REPORT_CATEGORIES:
        abort(400, description="Карта сүзгісі үшін тізімдегі санатты таңдаңыз.")
    with report_db() as db:
        rows = db.execute("""
            SELECT id, title, address, status, latitude, longitude
            FROM reports
            WHERE latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180
              AND (? = '' OR category = ?)
            ORDER BY id DESC
        """, (selected_category, selected_category)).fetchall()
    columns = {status: [] for status in REPORT_STATUSES}
    for row in rows:
        columns.get(row["status"], columns[REPORT_STATUSES[0]]).append(row)
    if selected_status:
        columns = {selected_status: columns[selected_status]}
    return render_template("map.html", columns=columns, focused=request.args.get("report", type=int),
                           statuses=REPORT_STATUSES, selected_status=selected_status,
                           categories=REPORT_CATEGORIES, selected_category=selected_category)


@app.get("/reports/summary")
@signed_in
def report_summary():
    require_role("admin")
    with report_db() as db:
        rows = db.execute("SELECT status, COUNT(*) AS count FROM reports GROUP BY status").fetchall()
    counts = {status: 0 for status in REPORT_STATUSES}
    for row in rows:
        status = row["status"] if row["status"] in counts else REPORT_STATUSES[0]
        counts[status] += row["count"]
    return render_template("report-summary.html", counts=counts, total=sum(counts.values()))


def csv_text(value):
    # Text fields may begin with spreadsheet formula prefixes.
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


@app.get("/reports/export.csv")
@signed_in
def export_reports():
    require_role("admin")
    with report_db() as db:
        rows = db.execute("""
            SELECT id, title, category, address, status, latitude, longitude
            FROM reports ORDER BY id DESC
        """).fetchall()
    content = StringIO(newline="")
    writer = csv.writer(content)
    writer.writerow(("№", "Атауы", "Санаты", "Мекенжайы", "Күйі", "Ендік", "Бойлық"))
    for row in rows:
        writer.writerow(csv_text(value) if isinstance(value, str) else value for value in row)
    return Response(
        "\ufeff" + content.getvalue(),
        content_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="qalafix-reports.csv"',
                 "Cache-Control": "private, no-store"},
    )


def report_photo(upload):
    if not upload or not upload.filename:
        return None
    data = upload.read(PHOTO_LIMIT + 1)
    if len(data) > PHOTO_LIMIT:
        raise ValueError("Фото көлемі 5 МБ-тан аспауы керек.")
    try:
        with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as image:
            if image.width * image.height > 20_000_000:
                raise ValueError("Фото өлшемі тым үлкен.")
            image = ImageOps.exif_transpose(image).convert("RGB")
            image.thumbnail((1600, 1600))
            output = BytesIO()
            image.save(output, format="JPEG", quality=88)
            return output.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError):
        raise ValueError("JPEG, PNG немесе WebP форматындағы жарамды фотоны таңдаңыз.")


@app.route("/add", methods=["GET", "POST"], endpoint="add")
@app.route("/reports", methods=["GET", "POST"])
@signed_in
def reports():
    if g.role == "worker" and request.method == "GET":
        return redirect(url_for("assignments"))
    require_role("resident", "admin")
    if request.endpoint == "add" and request.method == "GET":
        return redirect(url_for("reports", _anchor="add-report"))
    draft = {}
    error = ""
    if request.method == "POST":
        require_role("resident")
        limits = {"title": 150, "category": 100, "address": 200, "description": 1000}
        draft = {field: request.form.get(field, "").strip() for field in limits}
        fields = {"title": "Мәселенің атауы", "category": "Санат",
                  "address": "Мекенжай", "description": "Сипаттама"}
        invalid = next((field for field, value in draft.items() if not value or len(value) > limits[field]), None)
        if invalid:
            error = f"{fields[invalid]} өрісін толтырыңыз. Ең көбі {limits[invalid]} таңба енгізіңіз."
        elif draft["category"] not in REPORT_CATEGORIES:
            error = "Тізімнен мәселе санатын таңдаңыз."
        else:
            try:
                latitude, longitude = report_location()
                photo = report_photo(request.files.get("photo"))
            except ValueError as exc:
                error = str(exc)
            else:
                with report_db() as db:
                    created = db.execute(
                        """INSERT INTO reports(title, category, address, description, photo, owner_id,
                                               latitude, longitude)
                           VALUES (:title, :category, :address, :description, :photo, :owner_id,
                                   :latitude, :longitude)""",
                        {**draft, "photo": photo, "owner_id": session["user_id"],
                         "latitude": latitude, "longitude": longitude},
                    )
                    db.execute(
                        "INSERT INTO report_history (report_id, new_status) VALUES (?, ?)",
                        (created.lastrowid, REPORT_STATUSES[0]),
                    )
                flash("Мәселе тіркелді. Күйін өтінім карточкасынан бақылай аласыз.")
                return back_to_reports(created.lastrowid)
        draft.update(latitude=request.form.get("latitude", ""), longitude=request.form.get("longitude", ""))
    query = request.args.get("q", "")
    category = request.args.get("category", "")
    invalid_category = bool(category and category not in REPORT_CATEGORIES)
    if invalid_category:
        category = ""
    status = request.args.get("status", "")
    invalid_status = bool(status and status not in REPORT_STATUSES)
    if invalid_status:
        status = ""
    sort = "support" if request.args.get("sort") == "support" else ""
    scope = request.args.get("scope", "")
    if scope not in ("mine", "following", "updates"):
        scope = ""
    # LIKE reserves %, _ and the escape character. Treat the query as literal text.
    escaped_query = query.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    pattern = f"%{escaped_query}%"
    history = defaultdict(list)
    with report_db() as db:
        rows = db.execute(
            """WITH available AS (
               SELECT id, title, category, address, description, status, owner_id, latitude, longitude,
                      photo IS NOT NULL AS has_photo, assignee_id,
                      completion_photo IS NOT NULL AS has_completion_photo,
                      (SELECT COUNT(*) FROM report_support WHERE report_id = reports.id) AS support_count,
                      EXISTS(SELECT 1 FROM report_support
                             WHERE report_id = reports.id AND user_id = :user_id) AS supported,
                      follows.report_id IS NOT NULL AS followed,
                      (SELECT COUNT(*) FROM report_history
                       WHERE report_id = reports.id AND id > follows.seen_event) AS updates
               FROM reports LEFT JOIN report_follows AS follows
                 ON follows.report_id = reports.id AND follows.user_id = :user_id
               )
               SELECT * FROM available
               WHERE (title LIKE :pattern ESCAPE '!' OR address LIKE :pattern ESCAPE '!')
                 AND (:category = '' OR category = :category)
                 AND (:status = '' OR status = :status)
                 AND CASE :scope WHEN 'mine' THEN owner_id = :user_id
                                 WHEN 'following' THEN followed
                                 WHEN 'updates' THEN updates > 0 ELSE 1 END
               ORDER BY CASE WHEN :sort = 'support' THEN support_count END DESC, id DESC""",
            dict(user_id=session["user_id"], pattern=pattern, category=category,
                 status=status, sort=sort, scope=scope),
        ).fetchall()
        if rows:
            visible_ids = {row["id"] for row in rows}
            for event in db.execute("""
                SELECT id, report_id, previous_status, new_status,
                       datetime(changed_at, '+5 hours') AS local_time
                FROM report_history ORDER BY id DESC
            """):
                if event["report_id"] in visible_ids:
                    history[event["report_id"]].append(event)
    workers = []
    if g.role == "admin":
        with accounts() as db:
            workers = db.execute("SELECT id, login FROM users WHERE role = 'worker' ORDER BY login").fetchall()
    return render_template(
        "reports.html", rows=rows, q=query,
        categories=REPORT_CATEGORIES, selected_category=category,
        invalid_category=invalid_category, draft=draft, error=error,
        statuses=REPORT_STATUSES, selected_status=status, invalid_status=invalid_status,
        selected_sort=sort, selected_scope=scope, history=history,
        opened=request.args.get("opened", type=int), workers=workers,
    )


def report_location():
    latitude = request.form.get("latitude", "")
    longitude = request.form.get("longitude", "")
    if not latitude and not longitude:
        return None, None
    try:
        lat, lon = float(latitude), float(longitude)
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            return round(lat, 5), round(lon, 5)
    except ValueError:
        pass
    raise ValueError("Координаттар жарамсыз. Орналасқан жерді қайта таңдаңыз.")


@app.post("/reports/<int:report_id>/follow")
@signed_in
def follow_report(report_id):
    require_role("resident")
    action = request.form.get("action")
    if action not in ("add", "remove", "read"):
        abort(400)
    with report_db() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM reports WHERE id = ?", (report_id,)).fetchone() is None:
            abort(404)
        user_id = session["user_id"]
        if action == "add":
            db.execute(
                """INSERT INTO report_follows (user_id, report_id, seen_event)
                   VALUES (?, ?, COALESCE((SELECT MAX(id) FROM report_history WHERE report_id = ?), 0))
                   ON CONFLICT (user_id, report_id) DO NOTHING""",
                (user_id, report_id, report_id),
            )
        elif action == "remove":
            db.execute("DELETE FROM report_follows WHERE user_id = ? AND report_id = ?", (user_id, report_id))
        else:
            event = request.form.get("seen_event", type=int)
            if event is None or not 0 < event < 2**63:
                abort(400)
            db.execute(
                """UPDATE report_follows SET seen_event = MAX(seen_event, ?)
                   WHERE user_id = ? AND report_id = ?
                     AND EXISTS (SELECT 1 FROM report_history WHERE report_id = ? AND id = ?)""",
                (event, user_id, report_id, report_id, event),
            )
    return back_to_reports(report_id)


@app.post("/reports/<int:report_id>/status")
@signed_in
def update_status(report_id):
    require_role("admin")
    status = request.form.get("new_status", "")
    if status not in REPORT_STATUSES:
        abort(400, description="Мәселе күйі жарамсыз.")
    with report_db() as db:
        db.execute("BEGIN IMMEDIATE")
        report = db.execute(
            "SELECT status FROM reports WHERE id = ?",
            (report_id,),
        ).fetchone()
        if report is None:
            abort(404, description="Өзгертуге болатын мәселе табылмады.")
        save_status(db, report_id, report["status"], status)
    flash("Мәселенің күйі сақталды.")
    return back_to_reports(report_id)


def save_status(db, report_id, previous, status):
    if previous != status:
        db.execute("UPDATE reports SET status = ? WHERE id = ?", (status, report_id))
        db.execute(
            "INSERT INTO report_history (report_id, previous_status, new_status) VALUES (?, ?, ?)",
            (report_id, previous, status),
        )


@app.post("/reports/<int:report_id>/assign")
@signed_in
def assign_report(report_id):
    require_role("admin")
    assignee = request.form.get("assignee_id", type=int)
    if assignee is None or not 0 < assignee < 2**63:
        abort(400)
    with accounts() as db:
        worker = db.execute("SELECT id FROM users WHERE id = %s AND role = 'worker'", (assignee,)).fetchone()
    if not worker:
        abort(400)
    with report_db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT status, completion_photo IS NOT NULL AS submitted FROM reports WHERE id = ?", (report_id,)
        ).fetchone()
        if row is None:
            abort(404)
        if row["status"] == REPORT_STATUSES[2] or row["submitted"]:
            flash("Бұл өтінімді қайта жіберу мүмкін емес.", "error")
            return back_to_reports(report_id)
        db.execute("UPDATE reports SET assignee_id = ? WHERE id = ?", (assignee, report_id))
        save_status(db, report_id, row["status"], REPORT_STATUSES[1])
    flash("Мәселе орындаушыға жіберілді.")
    return back_to_reports(report_id)


@app.get("/assignments")
@signed_in
def assignments():
    require_role("worker")
    with report_db() as db:
        rows = db.execute("""
            SELECT id, title, category, address, description, status, latitude, longitude,
                   photo IS NOT NULL AS has_photo, completion_photo IS NOT NULL AS submitted
            FROM reports WHERE assignee_id = ?
            ORDER BY status = ? OR completion_photo IS NOT NULL, id DESC
        """, (session["user_id"], REPORT_STATUSES[2])).fetchall()
    opened = request.args.get("opened", type=int)
    if opened is None and rows and not rows[0]["submitted"] and rows[0]["status"] != REPORT_STATUSES[2]:
        opened = rows[0]["id"]
    return render_template("assignments.html", rows=rows, resolved=REPORT_STATUSES[2], opened=opened)


@app.post("/assignments/<int:report_id>/complete")
@signed_in
def complete_assignment(report_id):
    require_role("worker")
    with report_db() as db:
        assigned = db.execute(
            "SELECT 1 FROM reports WHERE id = ? AND assignee_id = ?", (report_id, session["user_id"])
        ).fetchone()
    if not assigned:
        abort(404)
    try:
        proof = report_photo(request.files.get("proof"))
        if proof is None:
            raise ValueError("Орындалған жұмыстың фотосын тіркеңіз.")
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("assignments", opened=report_id, _anchor=f"report-{report_id}"))
    with report_db() as db:
        updated = db.execute("""
            UPDATE reports SET completion_photo = ?
            WHERE id = ? AND assignee_id = ? AND completion_photo IS NULL AND status IS NOT ?
        """, (proof, report_id, session["user_id"], REPORT_STATUSES[2])).rowcount
    if not updated:
        flash("Бұл тапсырмаға фото қабылданбайды. Тапсырманың күйін тексеріңіз.", "error")
    else:
        flash("Фото әкімшіге жіберілді.")
    return redirect(url_for("assignments", opened=report_id, _anchor=f"report-{report_id}"))


@app.get("/reports/similar")
@signed_in
def similar_reports():
    require_role("resident")
    address = request.args.get("address", "").strip()
    category = request.args.get("category", "")
    if not 4 <= len(address) <= 200 or category not in REPORT_CATEGORIES:
        return jsonify([])
    key = address_key(address)
    if not key:
        return jsonify([])
    matches = []
    with report_db() as db:
        candidates = db.execute(
            """SELECT id, title FROM reports
               WHERE category = ? AND COALESCE(status, '') != 'Шешілді'
                 AND address_key(address) = ?
               ORDER BY id DESC LIMIT 3""",
            (category, key),
        )
        for row in candidates:
            matches.append({
                "title": row["title"],
                "url": url_for("reports", category=category, opened=row["id"],
                               _anchor=f"report-{row['id']}"),
            })
    return jsonify(matches)


@app.post("/reports/<int:report_id>/support")
@signed_in
def report_support(report_id):
    require_role("resident")
    action = request.form.get("action")
    if action not in ("add", "remove"):
        abort(400)
    with report_db() as db:
        db.execute("BEGIN IMMEDIATE")
        report = db.execute("SELECT owner_id FROM reports WHERE id = ?", (report_id,)).fetchone()
        if report is None:
            abort(404)
        user_id = session["user_id"]
        if report["owner_id"] == user_id:
            abort(403, description="Өз өтініміңізді қолдай алмайсыз.")
        if action == "add":
            db.execute(
                """INSERT INTO report_support (report_id, user_id) VALUES (?, ?)
                   ON CONFLICT (report_id, user_id) DO NOTHING""",
                (report_id, user_id),
            )
        else:
            db.execute(
                "DELETE FROM report_support WHERE report_id = ? AND user_id = ?",
                (report_id, user_id),
            )
    return back_to_reports(report_id)


def back_to_reports(report_id):
    scope = request.form.get("scope", "")
    if request.endpoint == "follow_report":
        action = request.form.get("action")
        if action == "remove" and scope in ("following", "updates"):
            scope = ""
        elif action == "read" and scope == "updates":
            scope = "following"
    return redirect(url_for(
        "reports", q=request.form.get("q", ""),
        category=request.form.get("category", ""),
        status=request.form.get("status", ""), sort=request.form.get("sort", ""),
        scope=scope,
        opened=report_id, _anchor=f"report-{report_id}",
    ))


@app.get("/reports/<int:report_id>/completion-photo", defaults={"proof": True})
@app.get("/reports/<int:report_id>/photo", defaults={"proof": False})
@signed_in
def photo(report_id, proof):
    with report_db() as db:
        row = db.execute("SELECT photo, completion_photo, assignee_id FROM reports WHERE id = ?", (report_id,)).fetchone()
    if row is None or (g.role == "worker" and row["assignee_id"] != session["user_id"]):
        abort(404)
    if proof:
        require_role("admin", "worker")
    data = row["completion_photo" if proof else "photo"]
    if data is None:
        abort(404)
    return Response(
        data, mimetype="image/jpeg",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"},
    )


if __name__ == "__main__":
    app.run()
