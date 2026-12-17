"""Run with python -m unittest -v test_integration from the QalaFix folder."""

import csv
import importlib.util
import io
import shutil
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

import psycopg
from PIL import Image
from werkzeug.security import generate_password_hash


class Rows(list):
    def fetchone(self):
        return next(iter(self), None)

    def fetchall(self):
        return self


class TestAccounts:
    users = {1: ("resident", "resident"), 2: ("admin", "admin"), 3: ("worker", "worker"),
             4: ("other-worker", "worker")}
    password_hash = generate_password_hash("IntegrationTest!")

    def execute(self, sql, values=()):
        if sql.startswith("SELECT role"):
            return Rows([(self.users[values[0]][1],)])
        if sql.startswith("SELECT id, login, password_hash"):
            return Rows([(id, login, self.password_hash) for id, (login, _) in self.users.items()
                         if login == values[0]])
        if sql.startswith("SELECT id, login"):
            return Rows([(id, login) for id, (login, role) in self.users.items() if role == "worker"])
        if sql.startswith("SELECT id FROM users"):
            return Rows([(id,) for id, (_, role) in self.users.items()
                         if id == values[0] and role == "worker"])
        raise AssertionError(sql)


class IntegrationTests(unittest.TestCase):
    def test_search_percent_and_underscore_as_text(self):
        self.assertEqual(self.submit(title="Road 50% complete").status_code, 302)
        self.assertEqual(self.submit(title="Road 50x complete", address="A_B").status_code, 302)
        percent = self.resident.get("/reports", query_string={"q": "50%"}).get_data(as_text=True)
        self.assertIn("Road 50% complete", percent)
        self.assertNotIn("Road 50x complete", percent)
        underscore = self.resident.get("/reports", query_string={"q": "_"}).get_data(as_text=True)
        self.assertIn("Road 50x complete", underscore)
        self.assertNotIn("Road 50% complete", underscore)

    def test_title_length_boundary(self):
        self.assertEqual(self.submit(title="A" * 150).status_code, 302)
        result = self.submit(title="A" * 151)
        self.assertIn("150", result.get_data(as_text=True))
        with self.project.report_db() as db:
            self.assertEqual(db.execute("SELECT length(title) FROM reports").fetchall()[0][0], 150)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reports").fetchone()[0], 1)

    def test_coordinate_limits(self):
        self.assertEqual(self.submit(latitude="-90", longitude="180").status_code, 302)
        result = self.submit(latitude="-90", longitude="180.00001")
        self.assertIn("Координаттар жарамсыз", result.get_data(as_text=True))
        with self.project.report_db() as db:
            rows = db.execute("SELECT latitude, longitude FROM reports").fetchall()
        self.assertEqual([tuple(row) for row in rows], [(-90.0, 180.0)])

    def test_invalid_original_photo(self):
        result = self.submit(photo=(io.BytesIO(b"not an image"), "example.png"))
        self.assertIn("жарамды фото", result.get_data(as_text=True))
        self.assert_empty_database()

    def test_wrong_password(self):
        client = self.project.app.test_client()
        client.get("/login")
        result = self.post(client, "/login", login="admin", password="Incorrect!")
        self.assertEqual(result.status_code, 200)
        with client.session_transaction() as session:
            self.assertNotIn("user_id", session)
        self.assertEqual(client.get("/reports").status_code, 302)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        source = Path(__file__).resolve().parent
        shutil.copyfile(source / "app.py", root / "app.py")
        shutil.copytree(source / "templates", root / "templates")
        name = "qalafix_integration_app"
        spec = importlib.util.spec_from_file_location(name, root / "app.py")
        self.project = importlib.util.module_from_spec(spec)
        sys.modules[name] = self.project
        self.addCleanup(sys.modules.pop, name)
        spec.loader.exec_module(self.project)

        @contextmanager
        def accounts():
            yield TestAccounts()

        self.project.accounts = accounts
        self.project.app.testing = True
        self.resident = self.login("resident")

    def login(self, login):
        client = self.project.app.test_client()
        client.get("/login")
        result = self.post(client, "/login", login=login, password="IntegrationTest!")
        self.assertEqual(result.status_code, 302)
        client.get("/", follow_redirects=True)
        return client

    def post(self, client, url, **data):
        with client.session_transaction() as session:
            token = session["csrf"]
        return client.post(url, data={**data, "csrf_token": token})

    def submit(self, **overrides):
        form = dict(title="Abay pothole", address="Abay 25", description="Road damage",
                    category=self.project.REPORT_CATEGORIES[0], latitude="44.848123", longitude="65.482987")
        return self.post(self.resident, "/reports", **{**form, **overrides})

    def assert_empty_database(self):
        with self.project.report_db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reports").fetchone()[0], 0)

    @staticmethod
    def proof():
        image = io.BytesIO()
        Image.new("RGB", (1800, 900), "teal").save(image, format="PNG")
        image.seek(0)
        return image, "proof.png"

    def test_full_workflow(self):
        admin, worker = self.login("admin"), self.login("worker")
        registered, reviewing, resolved = self.project.REPORT_STATUSES
        self.assertEqual(self.submit().status_code, 302)
        self.assert_report_in_column(registered)
        self.assertEqual(self.post(admin, "/reports/1/assign", assignee_id=3).status_code, 302)
        self.assert_report_in_column(reviewing)
        self.assertIn("44.84812, 65.48299", worker.get("/assignments?opened=1").get_data(as_text=True))
        self.assertEqual(self.post(worker, "/assignments/1/complete", proof=self.proof()).status_code, 302)
        response = admin.get("/reports/1/completion-photo")
        self.assertEqual(response.mimetype, "image/jpeg")
        with Image.open(io.BytesIO(response.data)) as image:
            self.assertEqual(image.size, (1600, 800))
        self.assert_report_in_column(reviewing)
        self.assertEqual(self.post(admin, "/reports/1/status", new_status=resolved).status_code, 302)
        self.assert_report_in_column(resolved)
        with self.project.report_db() as db:
            statuses = db.execute("SELECT new_status FROM report_history ORDER BY id").fetchall()
        self.assertEqual([row[0] for row in statuses], [registered, reviewing, resolved])

    def assert_report_in_column(self, status):
        html = self.resident.get("/map").get_data(as_text=True)
        column = html.split(f'data-status="{status}"', 1)[1].split("</section>", 1)[0]
        self.assertIn("Abay pothole", column)

    def test_empty_form_rejected(self):
        result = self.submit(title=" ")
        self.assertEqual(result.status_code, 200)
        self.assertIn('role="alert"', result.get_data(as_text=True))
        self.assert_empty_database()

    def test_invalid_coordinates_rejected(self):
        result = self.submit(latitude="91")
        self.assertIn("Координаттар жарамсыз", result.get_data(as_text=True))
        self.assert_empty_database()

    def test_coordinates_round_trip(self):
        self.assertEqual(self.submit().status_code, 302)
        with self.project.report_db() as db:
            row = db.execute("SELECT latitude, longitude FROM reports").fetchone()
        self.assertEqual(tuple(row), (44.84812, 65.48299))
        self.assertIn('data-latitude="44.84812"', self.resident.get("/map").get_data(as_text=True))

    def test_assignment_access_and_missing_proof(self):
        self.submit()
        admin, worker, other = self.login("admin"), self.login("worker"), self.login("other-worker")
        self.assertEqual(self.post(self.resident, "/reports/1/status", new_status="Шешілді").status_code, 403)
        self.assertEqual(self.post(admin, "/reports/1/assign", assignee_id=3).status_code, 302)
        self.assertNotIn("Abay pothole", other.get("/assignments").get_data(as_text=True))
        self.assertEqual(self.post(other, "/assignments/1/complete", proof=self.proof()).status_code, 404)
        self.assertEqual(self.post(worker, "/assignments/1/complete").status_code, 302)
        self.assertEqual(admin.get("/reports/1/completion-photo").status_code, 404)

    def test_accounts_outage_and_recovery(self):
        @contextmanager
        def offline_accounts():
            raise psycopg.OperationalError("simulated connection failure")
            yield

        accounts = self.project.accounts
        self.project.accounts = offline_accounts
        response = self.resident.get("/reports")
        self.assertEqual(response.status_code, 503)
        self.assertIn("Қызмет уақытша қолжетімсіз", response.get_data(as_text=True))
        self.project.accounts = accounts
        self.assertEqual(self.resident.get("/reports").status_code, 200)

    def test_map_filter(self):
        self.submit()
        status = self.project.REPORT_STATUSES
        matched = self.resident.get("/map", query_string={"status": status[0]}).get_data(as_text=True)
        self.assertIn("Abay pothole", matched)
        self.assertNotIn(f'data-status="{status[1]}"', matched)
        empty = self.resident.get("/map", query_string={"status": status[2]}).get_data(as_text=True)
        self.assertIn("Бұл күйде мәселе жоқ.", empty)
        self.assertEqual(self.resident.get("/map?status=invalid").status_code, 400)
        self.assertEqual(self.resident.get("/map?status=").status_code, 200)

    def test_admin_export(self):
        admin = self.login("admin")
        self.submit(title="=1+1", address="Abay, 25")
        self.assertEqual(self.resident.get("/reports/export.csv").status_code, 403)
        self.assertEqual(self.login("worker").get("/reports/export.csv").status_code, 403)
        response = admin.get("/reports/export.csv")
        self.assertEqual(response.status_code, 200)
        self.assertIn("attachment", response.headers["Content-Disposition"])
        rows = list(csv.reader(io.StringIO(response.data.decode("utf-8-sig"))))
        self.assertEqual(rows[1][1], "'=1+1")
        self.assertEqual(rows[1][3], "Abay, 25")
        self.assertEqual(rows[1][-2:], ["44.84812", "65.48299"])

    def test_report_share_link(self):
        self.submit()
        html = self.resident.get("/reports").get_data(as_text=True)
        self.assertIn('data-report-link href="/reports?opened=1#report-1"', html)
        self.assertIn("data-copy-report-link", html)
        opened = self.resident.get("/reports?opened=1").get_data(as_text=True)
        self.assertRegex(opened, r'id="report-1"\s+open')

    def test_map_category_and_status(self):
        road, lighting = self.project.REPORT_CATEGORIES[:2]
        self.assertEqual(self.submit(category=road).status_code, 302)
        self.assertEqual(self.submit(category=lighting, title="Broken lamp").status_code, 302)
        admin = self.login("admin")
        registered, reviewing = self.project.REPORT_STATUSES[:2]
        self.assertEqual(self.post(admin, "/reports/1/status", new_status=reviewing).status_code, 302)
        result = self.resident.get("/map", query_string={"category": road, "status": reviewing})
        self.assertIn("Abay pothole", result.get_data(as_text=True))
        self.assertNotIn("Broken lamp", result.get_data(as_text=True))
        empty = self.resident.get("/map", query_string={"category": road, "status": registered})
        self.assertNotIn("Abay pothole", empty.get_data(as_text=True))
        self.assertEqual(self.resident.get("/map?category=unknown").status_code, 400)

    def test_admin_summary(self):
        self.submit()
        admin = self.login("admin")
        reviewing = self.project.REPORT_STATUSES[1]
        self.assertEqual(self.post(admin, "/reports/1/status", new_status=reviewing).status_code, 302)
        response = admin.get("/reports/summary")
        self.assertEqual(response.status_code, 200)
        self.assertIn(f"<strong>1</strong>{reviewing}", response.get_data(as_text=True))
        self.assertIn("<strong>0</strong>Тіркелді", response.get_data(as_text=True))
        self.assertEqual(self.resident.get("/reports/summary").status_code, 403)
