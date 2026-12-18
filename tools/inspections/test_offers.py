"""Time options: send windows, tenant picks, 2 per window, reminder after 1 day, flag after 2.

Run: python -m unittest tools.inspections.test_offers
"""
import datetime, os, tempfile, unittest
from unittest import mock

os.environ.setdefault("INSPECTIONS_DB", os.path.join(tempfile.mkdtemp(), "insp.db"))
from tools.inspections import store, appts, offers, msgtemplates

store.DB_PATH = os.path.join(tempfile.mkdtemp(), "offers.db")
store.init()

FACTS = {
    "L1": {"tenants": [{"name": "Pat Doe", "phone": "336-555-0101", "email": "pat@x.com"}], "pets": [],
           "pet_notes": [], "address": "1904 Hardie St", "unit_id": "54"},
    "L2": {"tenants": [{"name": "Sam Roe", "phone": "336-555-0102", "email": ""}], "pets": [{"type": "Dog"}],
           "pet_notes": [], "address": "1906 Hardie St", "unit_id": "55"},
    "L3": {"tenants": [{"name": "Kim Lee", "phone": "336-555-0103", "email": ""}], "pets": [], "pet_notes": [],
           "address": "1908 Hardie St", "unit_id": "56"},
    "L4": {"tenants": [{"name": "No Phone", "phone": "", "email": ""}], "pets": [], "pet_notes": [],
           "address": "1910 Hardie St", "unit_id": "57"},
}
WINS = [{"date": "2026-12-03", "start": "09:00", "end": "12:00"},
        {"date": "2026-12-02", "start": "13:00", "end": "16:00"}]


class OfferTests(unittest.TestCase):
    def setUp(self):
        self._orig_db = store.DB_PATH
        self.addCleanup(setattr, store, "DB_PATH", self._orig_db)
        store.DB_PATH = os.path.join(tempfile.mkdtemp(), "offers.db")
        store.init()
        store.save_staff([{"id": "brooks", "name": "Brooks", "role": "Inspector", "email": "brooks@x.com"}])
        self.now = datetime.datetime(2026, 12, 1, 10, 0)
        self.p = [mock.patch.object(appts, "now", return_value=self.now),
                  mock.patch.object(appts, "lease_facts", side_effect=lambda lid: dict(FACTS.get(str(lid), {
                      "tenants": [], "pets": [], "pet_notes": [], "address": None, "unit_id": None}))),
                  mock.patch.object(appts.gcal, "configured", return_value=True),
                  mock.patch.object(appts.gcal, "create_event", return_value=("ev1", "https://cal/ev1")),
                  mock.patch.object(appts.contact, "send_text")]
        self.m = [x.start() for x in self.p]
        self.text = self.m[-1]

    def tearDown(self):
        for x in self.p:
            x.stop()

    def texts(self):
        return [c.args[1] for c in self.text.call_args_list]

    def test_send_texts_each_home_with_link_and_sorted_options(self):
        r = offers.send(["L1", "L2", "L4", "NOPE"], WINS, "brooks", author="Katie")
        self.assertEqual([w["id"] for w in r["windows"]], ["w1", "w2"])
        self.assertTrue(r["windows"][0]["start"].startswith("2026-12-02T13:00"))      # sorted by time
        self.assertEqual([x["address"] for x in r["sent"]], ["1904 Hardie St", "1906 Hardie St", "1910 Hardie St"])
        self.assertEqual(r["skipped"][0]["lease_id"], "NOPE")
        t = self.texts()
        self.assertEqual(len(t), 2)                                       # L4 has no phone
        self.assertIn("/inspections/pick/", t[0])
        self.assertIn("Wed, Dec 2, 1 PM to 4 PM; Thu, Dec 3, 9 AM to 12 PM", t[0])
        self.assertNotIn("pets", t[0].lower().split("hvac")[0])           # no pet line without pets
        self.assertIn("pets secured", t[1])                               # L2 has a dog
        o4 = store.offers(lease_id="L4")[0]
        self.assertEqual(o4["sent_at"], "")                               # not texted: never reminded or flagged
        self.assertIn("No tenant phone", o4["history"][-1]["what"])

    def test_key_entry_for_several_homes(self):
        sched = {"rows": [{"lease_id": "L1", "lat": 36.20, "lng": -79.84}, {"lease_id": "L3", "lat": 36.10, "lng": -79.84},
                          {"lease_id": "L4", "lat": 36.30, "lng": -79.84}, {"lease_id": "L2", "lat": 36.11, "lng": -79.84}]}
        with mock.patch("tools.inspections.schedule.load", return_value=sched):
            plan = appts.plan_key_entry(["L1", "L2", "L3", "L4"], "2026-12-03", "09:00", 3, 2)
            self.assertEqual([p["lease_id"] for p in plan], ["L3", "L2", "L1", "L4"])   # nearest-next from the office
            self.assertEqual([p["window"] for p in plan], [1, 1, 2, 2])
            self.assertEqual(plan[2]["when"], "12 PM to 3 PM")
            self.assertTrue(plan[1]["pets"])                                         # warning, not a block
            r = appts.book_key_entry(["L1", "L2", "L3", "L4"], "2026-12-03", "brooks", per_window=2, author="Brooks")
            self.assertEqual(sorted(x["lease_id"] for x in r["booked"]), ["L1", "L3", "L4"])
            self.assertEqual(r["skipped"][0]["lease_id"], "L2")
            self.assertIn("pets", r["skipped"][0]["why"])
            r2 = appts.book_key_entry(["L2"], "2026-12-03", "brooks", pets_ok=True)
            self.assertEqual(len(r2["booked"]), 1)
            again = appts.plan_key_entry(["L1"], "2026-12-04")
            self.assertIn("already booked", again[0]["problem"])
        t = self.texts()
        self.assertIn("let ourselves in with a key", t[0])
        self.assertNotIn("put away", t[0])
        self.assertIn("pets are put away or crated", t[-1])                       # L2 text asks to put the dog away
        a = store.appointment(r["booked"][0]["id"])
        self.assertTrue(a["key_entry"])
        late = appts.book_key_entry(["L4"], "2026-12-01", "brooks", start_time="15:00")    # under 24 hours' notice
        self.assertFalse(late["booked"])
        self.assertIn("already booked", late["skipped"][0]["why"])
        late = appts.book_key_entry(["L3"], "2026-12-01", "brooks", start_time="15:00", pets_ok=True)
        self.assertIn("already booked", late["skipped"][0]["why"])
        store.update_appointment(a["id"], status="cancelled")
        late = appts.book_key_entry([a["lease_id"]], "2026-12-01", "brooks", start_time="15:00")
        self.assertIn("notice", late["skipped"][0]["why"])

    def test_single_key_entry_with_pets_needs_the_box(self):
        with self.assertRaisesRegex(ValueError, "pets box"):
            appts.book("L2", "2026-12-03", "09:00", "brooks", end_time="12:00", key_entry=True)
        a = appts.book("L2", "2026-12-03", "09:00", "brooks", end_time="12:00", key_entry=True, pets_ok=True)
        self.assertTrue(a["key_entry"])
        appts.reschedule(a["id"], "2026-12-04", "09:00", end_time="12:00")             # keeps working once accepted

    def test_booking_directly_closes_time_options(self):
        offers.send(["L1"], WINS, "brooks")
        appts.book("L1", "2026-12-04", "10:00", "brooks")
        o = store.offers(lease_id="L1")[0]
        self.assertEqual(o["status"], "replaced")
        self.text.reset_mock()
        with mock.patch.object(appts, "now", return_value=self.now + datetime.timedelta(hours=30)):
            offers.tick()
        self.assertEqual(self.texts(), [])                                         # no reminder for a booked home

    def test_booking_creates_the_rentcheck_walkthrough_when_missing(self):
        from tools.inspections import rcwalk, rentcheck
        with mock.patch.object(appts, "RC_ASYNC", False), mock.patch.object(rentcheck, "configured", return_value=True), \
                mock.patch.object(rcwalk, "move_due_to", return_value="No open inspection in RentCheck to update") as mv, \
                mock.patch.object(rcwalk, "create_walkthrough", return_value={"assigned": "Brooks", "due": "2026-12-03",
                                                                             "inspection_id": "rc1"}) as mk:
            a = appts.book("L1", "2026-12-03", "10:00", "brooks")
            mk.assert_called_once_with("L1", "brooks", due_date="2026-12-03", author="booking", exact_due=True)
            self.assertIn("Created the walkthrough", a["result"]["rentcheck"])
            appts.book("L3", "2026-12-03", "11:00", "brooks", kind="Move-out")       # only routine walkthroughs
            self.assertEqual(mk.call_count, 1)
            mv.return_value = "RentCheck due date set to 2026-12-04"                 # already in RentCheck: just move it
            r = appts.reschedule(a["id"], "2026-12-04", "10:00")
            self.assertEqual(r["result"]["rentcheck"], "RentCheck due date set to 2026-12-04")
            self.assertEqual(mk.call_count, 1)
            mv.return_value = "No open inspection in RentCheck to update"
            mk.side_effect = ValueError("Couldn't find this unit in RentCheck.")
            b = appts.book("L4", "2026-12-03", "13:00", "brooks")
            self.assertIn("not updated", b["result"]["rentcheck"])
            self.assertEqual(store.appointment(b["id"])["rentcheck_error"], "Couldn't find this unit in RentCheck.")
            mk.side_effect = None
            appts._rentcheck_work(b["id"])                                            # retry clears it
            self.assertEqual(store.appointment(b["id"])["rentcheck_error"], "")

    def test_validation(self):
        with self.assertRaises(ValueError):
            offers.send(["L1"], [{"date": "2026-11-30", "start": "09:00", "end": "12:00"}], "brooks")   # past
        with self.assertRaises(ValueError):
            offers.send(["L1"], [{"date": "2026-12-03", "start": "12:00", "end": "09:00"}], "brooks")   # backwards
        with self.assertRaises(ValueError):
            offers.send(["L1"], WINS, "nobody")
        with self.assertRaises(ValueError):
            offers.send(["L1"], [WINS[0]] * 2, "brooks")                                               # duplicate
        with self.assertRaises(ValueError):
            offers.send([], WINS, "brooks")

    def test_pick_books_window_and_cap_of_2(self):
        r = offers.send(["L1", "L2", "L3"], WINS, "brooks")
        toks = {x["lease_id"]: store.offer(x["id"])["token"] for x in r["sent"]}
        self.text.reset_mock()
        o, a = offers.choose(toks["L1"], "w1")
        self.assertEqual((o["status"], a["start"], a["end"]), ("booked", "2026-12-02T13:00:00", "2026-12-02T16:00:00"))
        self.assertTrue(a["window"]) and self.assertFalse(a["key_entry"])
        self.assertEqual(a["offer_id"], o["id"])
        self.assertIn("between 1 PM and 4 PM", self.texts()[0])          # window confirmation text
        self.assertIn("Thanks Pat", self.texts()[0])
        offers.choose(toks["L2"], "w1")                                   # 2nd household: same inspector, double-up ok
        o3 = store.offer(token=toks["L3"])
        states = {w["id"]: w["state"] for w in offers.windows_for(o3)}
        self.assertEqual(states, {"w1": "full", "w2": "open"})           # w1 disappears for the 3rd home
        with self.assertRaises(ValueError) as e:
            offers.choose(toks["L3"], "w1")
        self.assertIn("filled up", str(e.exception))
        self.assertEqual(store.offer(token=toks["L3"])["status"], "open")
        offers.choose(toks["L3"], "w2")
        with self.assertRaises(ValueError):                              # already booked
            offers.choose(toks["L3"], "w2")

    def test_claim_is_atomic(self):
        r = offers.send(["L1", "L2", "L3"], WINS, "brooks", cap=1)
        ids = [x["id"] for x in r["sent"]]
        self.assertTrue(store.claim_window(ids[0], "w1", 1))
        self.assertFalse(store.claim_window(ids[1], "w1", 1))
        self.assertTrue(store.claim_window(ids[1], "w2", 1))

    def test_failed_booking_releases_the_window(self):
        r = offers.send(["L1"], WINS, "brooks")
        tok = store.offer(r["sent"][0]["id"])["token"]
        with mock.patch.object(appts, "book", side_effect=RuntimeError("calendar down")):
            with self.assertRaises(ValueError):
                offers.choose(tok, "w1")
        o = store.offer(token=tok)
        self.assertEqual((o["status"], o["chosen"]), ("open", ""))
        self.assertEqual(store.window_taken(o["batch"], "w1"), 0)

    def test_none_work_flags(self):
        r = offers.send(["L1"], WINS, "brooks")
        tok = store.offer(r["sent"][0]["id"])["token"]
        with mock.patch.object(offers, "_slack") as sl:
            o = offers.none_work(tok, "Weekdays after 5 only")
        self.assertEqual((o["status"], o["tenant_message"]), ("none_work", "Weekdays after 5 only"))
        self.assertIn("none of the offered", sl.call_args.args[0])
        self.assertTrue(any(x["status"] == "none_work" for x in offers.active()))
        offers.choose(tok, "w2")                                          # can still pick later
        self.assertEqual(store.offer(token=tok)["status"], "booked")

    def test_reminder_after_1_day_then_flag_after_2(self):
        r = offers.send(["L1"], WINS, "brooks")
        oid = r["sent"][0]["id"]
        self.text.reset_mock()
        ago = lambda h: (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=h)).replace(
            microsecond=0).isoformat()
        store.update_offer(oid, sent_at=ago(10))
        self.assertEqual(offers.tick()["reminded"], 0)
        store.update_offer(oid, sent_at=ago(25))
        with mock.patch.object(appts, "now", return_value=datetime.datetime(2026, 12, 1, 21, 0)):
            self.assertEqual(offers.tick()["reminded"], 0)                # quiet hours: no text at 9 PM
        self.assertEqual(offers.tick()["reminded"], 1)
        self.assertIn("please pick a time", self.texts()[0])
        self.assertEqual(offers.tick()["reminded"], 0)                    # only once
        store.update_offer(oid, sent_at=ago(49))
        with mock.patch.object(offers, "_slack") as sl:
            self.assertEqual(offers.tick()["flagged"], 1)
            self.assertEqual(offers.tick()["flagged"], 0)
        self.assertEqual(sl.call_count, 1)
        self.assertEqual(store.offer(oid)["status"], "no_response")
        tok = store.offer(oid)["token"]
        offers.choose(tok, "w1")                                          # tenant can still pick
        self.assertEqual(store.offer(oid)["status"], "booked")

    def test_expired_when_windows_pass(self):
        r = offers.send(["L1"], WINS, "brooks")
        oid = r["sent"][0]["id"]
        with mock.patch.object(appts, "now", return_value=datetime.datetime(2026, 12, 4, 10, 0)):
            self.assertEqual(offers.tick()["expired"], 1)
        self.assertEqual(store.offer(oid)["status"], "expired")

    def test_resend_replaces_and_skips_booked(self):
        r1 = offers.send(["L1"], WINS, "brooks")
        r2 = offers.send(["L1"], [{"date": "2026-12-04", "start": "09:00", "end": "11:00"}], "brooks")
        self.assertEqual(store.offer(r1["sent"][0]["id"])["status"], "replaced")
        offers.choose(store.offer(r2["sent"][0]["id"])["token"], "w1")
        r3 = offers.send(["L1"], WINS, "brooks")
        self.assertEqual(r3["sent"], [])
        self.assertIn("already booked", r3["skipped"][0]["why"])

    def test_cancel_and_resend(self):
        r = offers.send(["L1"], WINS, "brooks")
        oid = r["sent"][0]["id"]
        self.text.reset_mock()
        offers.resend(oid)
        self.assertEqual(len(self.texts()), 1)
        offers.cancel(oid)
        with self.assertRaises(ValueError):
            offers.choose(store.offer(oid)["token"], "w1")

    def test_window_reminder_text(self):
        r = offers.send(["L1"], WINS, "brooks")
        _, a = offers.choose(store.offer(r["sent"][0]["id"])["token"], "w2")
        msg = appts.message("reminder", a, {"name": "Brooks"})
        self.assertIn("between 9 AM and 12 PM", msg)


class PickPageTests(unittest.TestCase):
    def test_pick_page_routes(self):
        import app as hub
        self._orig_db = store.DB_PATH
        self.addCleanup(setattr, store, "DB_PATH", self._orig_db)
        store.DB_PATH = os.path.join(tempfile.mkdtemp(), "offers.db")
        store.init()
        store.save_staff([{"id": "brooks", "name": "Brooks", "role": "Inspector", "email": "brooks@x.com"}])
        now = datetime.datetime(2026, 12, 1, 10, 0)
        with mock.patch.object(appts, "now", return_value=now), \
             mock.patch.object(appts, "lease_facts", side_effect=lambda lid: dict(FACTS[str(lid)])), \
             mock.patch.object(appts.gcal, "configured", return_value=False), \
             mock.patch.object(appts.contact, "send_text"):
            r = offers.send(["L1", "L2"], WINS, "brooks")
            tok = store.offer(r["sent"][0]["id"])["token"]
            c = hub.app.test_client()
            page = c.get("/inspections/pick/" + tok)
            self.assertEqual(page.status_code, 200)
            html = page.get_data(as_text=True)
            self.assertIn("Pick your inspection time", html)
            self.assertIn("1 PM to 4 PM", html)
            self.assertEqual(c.get("/inspections/pick/nope").status_code, 404)
            j = c.post("/inspections/pick/" + tok, json={"window": "w2"}).get_json()
            self.assertEqual((j["day"], j["from"], j["to"]), ("Thu, Dec 3", "9 AM", "12 PM"))
            again = c.get("/inspections/pick/" + tok).get_data(as_text=True)
            self.assertIn("You're booked", again)
            bad = c.post("/inspections/pick/" + store.offer(r["sent"][1]["id"])["token"], json={"window": "w9"})
            self.assertEqual(bad.status_code, 400)


if __name__ == "__main__":
    unittest.main()
