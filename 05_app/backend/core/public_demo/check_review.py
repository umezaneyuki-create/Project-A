"""Run against the local fixed snapshot, not Django's development DB."""
import os
import unittest
import django
os.environ["DJANGO_SETTINGS_MODULE"] = "core.public_demo.settings"
django.setup()

from django.conf import settings
from django.test import Client
from django.db import connection, transaction, DatabaseError
from core.models import Notebook, SystemUser, ContactMessage
from .photo_target import guard
from .validate import fingerprint


def login(role):
    client = Client(HTTP_HOST="127.0.0.1")
    base = settings.ROOT.parent if settings.PHOTO_MODE else settings.ROOT
    response = client.post("/",{"role":role,"key":(base/"review.key").read_text()})
    if response.status_code!=302:
        raise RuntimeError("login failed")
    return client


class ReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        guard()
        cls.before = fingerprint()

    @classmethod
    def tearDownClass(cls):
        if fingerprint()!=cls.before:
            raise RuntimeError("Snapshot changed")

    def test_dates(self):
        c = login("record")
        for day in ("2026-12-01","2026-12-25","2027-01-07","2027-02-03","2027-02-26","2027-02-28"):
            self.assertEqual(c.get("/staff/today/",{"demo_day":day}).status_code,302)
            for url in ("/staff/today/","/staff/notebooks/","/staff/activity-plans/?mode=day"):
                with self.subTest(day=day,url=url):
                    r = c.get(url)
                    self.assertEqual(r.status_code,200)
                    self.assertTrue(day.encode() in r.content)
        self.assertEqual(c.get("/staff/today/?demo_day=2027-03-01").status_code,400)
        self.assertEqual(login("check").session.get("day"),None)

    def test_family(self):
        a = login("family")
        b = login("self")
        u = SystemUser.objects.get(account_type="本人")
        n = Notebook.objects.filter(facility_user=u.facility_user).first()
        url = f"/family/notebooks/{n.pk}/"
        self.assertIn(a.get(url).status_code,(403,404))
        self.assertEqual(b.get(url).status_code,200)
        self.assertEqual(a.get("/staff/today/").status_code,403)
        self.assertEqual(a.get("/family/").status_code,200)
        self.assertIn(a.get("/family/notebook-photos/999999/image/").status_code,(403,404))
        self.assertEqual(login("record").get("/family/").status_code,403)

    def test_reject(self):
        c = login("record")
        for url in ("/staff/water-records/1/add/","/staff/messages/drafts/autosave/",
                    "/staff/photos/","/staff/accounts/","/staff/notebooks/1/","/staff/today/"):
            for method in ("post","put","delete","patch"):
                self.assertEqual(getattr(c,method)(url).status_code,403)
        self.assertEqual(c.get("/staff/accounts/").status_code,403)
        self.assertEqual(c.get("/staff/login/").status_code,403)
        self.assertFalse(settings.OPENAI_API_KEY)
        self.assertTrue(settings.EMAIL_BACKEND.endswith("dummy.EmailBackend"))

    def test_storage_and_isolation(self):
        from core.photo_storage import private_photo_storage
        from core.public_demo.photo_target import guard
        from django.core.management.base import CommandError
        first, second = login("check"), login("record")
        first.get("/staff/today/?demo_day=2026-12-25")
        self.assertEqual(first.session["day"], "2026-12-25")
        self.assertNotIn("day",second.session)
        options = second.get("/staff/today/").content.split(b'data-tools="')[1].split(b'"')[0]
        self.assertNotIn("公開".encode(),options)
        self.assertNotIn("確認".encode(),options)
        with self.assertRaises(PermissionError):
            private_photo_storage.delete("nonexistent-probe")
        with self.assertRaises(PermissionError):
            private_photo_storage.save("nonexistent-probe",None)
        with self.assertRaises(CommandError):
            guard(True)
        self.assertEqual(Client(HTTP_HOST="127.0.0.1",enforce_csrf_checks=True).post("/",{}).status_code,403)

    def test_runtime(self):
        with connection.cursor() as cur:
            cur.execute("""select count(*) from pg_tables where schemaname='public' and
                has_table_privilege(current_user,quote_ident(schemaname)||'.'||quote_ident(tablename),
                                    'INSERT,UPDATE,DELETE,TRUNCATE')""")
            self.assertEqual(cur.fetchone()[0],0)
            with self.assertRaises(DatabaseError), transaction.atomic():
                cur.execute("update core_notebook set body=body where false")
        c = login("check")
        for url in ("/staff/messages/","/staff/notebooks/?history_search=1&start_date=2026-12-01&end_date=2027-02-28",
                    "/staff/facility-users/1/health/","/staff/water-records/1/","/staff/notebooks/1/",
                    "/staff/meal-menus/","/staff/bath-plans/","/staff/activity-records/","/staff/photos/"):
            with self.subTest(url=url):
                r = c.get(url)
                self.assertEqual(r.status_code,200)
        self.assertEqual(login("family").get("/family/messages/").status_code,200)


if __name__=="__main__":
    unittest.main(verbosity=2)
