"""Local, read-only checks for the photo tour."""
import unittest
from contextlib import closing
from datetime import timedelta
from .check_photos import photo_guard, fingerprint, read, settings, Client, verify
from .plan import START


def visitor():
    return Client(HTTP_HOST="127.0.0.1")


class TourTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not settings.PUBLIC_TOUR:
            raise RuntimeError("FIXED_ENTRY=tour required")
        photo_guard()
        cls.report = read("run.json")
        cls.before = fingerprint()
        if list(cls.before) != cls.report["fingerprint"]:
            raise RuntimeError("Baseline mismatch")
        verify(cls.report["photos"])

    @classmethod
    def tearDownClass(cls):
        if fingerprint() != cls.before:
            raise RuntimeError("Snapshot changed")

    def enter(self, role):
        c = visitor()
        self.assertEqual(c.post("/", {"role": role}).status_code, 302)
        self.assertEqual(c.session["demo_role"], role)
        return c

    def test_entry(self):
        c = visitor()
        for data in ({"role": "admin"}, {"role": ["self", "family"]},
                     {"role": "record", "user_id": 1}, {"role": "family", "facility_user_id": 4}):
            self.assertEqual(c.post("/", data).status_code, 403)
        csrf = Client(HTTP_HOST="127.0.0.1", enforce_csrf_checks=True)
        self.assertEqual(csrf.post("/", {"role": "self"}).status_code, 403)
        for path in ("/experience/", "/staff/today/", "/family/"):
            self.assertEqual(c.get(path).url, "/")

    def test_entry_with_tracking_query(self):
        c = Client(HTTP_HOST="127.0.0.1", enforce_csrf_checks=True)
        url = "/?utm_source=chatgpt.com"
        response = c.get(url)
        self.assertIn(b'<form method="post" action="/">', response.content)
        data = {"role": "family", "csrfmiddlewaretoken": c.cookies[settings.CSRF_COOKIE_NAME].value}
        self.assertEqual(c.post(url, data).status_code, 403)
        self.assertEqual(c.post("/", data).url, "/experience/")

    def test_dates_and_switch(self):
        c, other = self.enter("family"), self.enter("self")
        for i in range(90):
            day = str(START + timedelta(days=i))
            self.assertEqual(c.get("/family/", {"demo_day": day}).url, "/family/?date="+day)
        self.assertEqual(c.get("/family/?demo_day=2027-03-01").status_code, 400)
        self.assertEqual(c.get("/family/").status_code, 200)
        self.assertEqual(c.session["day"], "2027-02-28")
        self.assertEqual(other.session["day"], "2027-01-07")
        old = visitor()
        old.cookies[settings.SESSION_COOKIE_NAME] = c.cookies[settings.SESSION_COOKIE_NAME].value
        self.assertEqual(c.post("/", {"role": "check"}).status_code, 302)
        self.assertEqual(old.get("/family/").url, "/")
        self.assertEqual(c.get("/family/").status_code, 403)
        self.assertEqual(c.session["day"], "2026-12-25")
        self.assertEqual(c.post("/staff/photos/", {"action": "delete"}).status_code, 403)
        self.assertEqual(other.post("/family/messages/new/").status_code, 403)

    def test_images(self):
        anon = visitor()
        clients = {1: self.enter("family"), 4: self.enter("self")}
        staff = self.enter("record")
        for row in self.report["photos"]:
            url = f"/staff/photos/{row['photo']}/image/"
            with closing(staff.get(url)) as response:
                self.assertEqual(response.status_code, 200)
            self.assertEqual(anon.get(url).url, "/")
            for c in clients.values():
                self.assertEqual(c.get(url).status_code, 403)
            for user, (note, rid, status) in row["relations"].items():
                url = f"/family/notebook-photos/{rid}/image/?notebook_id={note}"
                self.assertEqual(anon.get(url).url, "/")
                for uid, c in clients.items():
                    allowed = int(user) == uid and status == "公開"
                    with closing(c.get(url)) as response:
                        self.assertIn(response.status_code, (200,) if allowed else (403, 404))


if __name__ == "__main__":
    unittest.main(verbosity=2)
