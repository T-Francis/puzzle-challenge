"""HTTP tests of the workshop server: cache headers, sign-in header, answers, undo, duplicates, stale answers, restart.
Run inside the server image: docker run --rm puzzle python3 -m unittest tests.test_server -v"""
import json, os, re, sys, tempfile, time, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
try:
    from starlette.testclient import TestClient
except ImportError:                                        # pipeline image: no web stack, these tests are skipped
    TestClient = None



HEADER = "Remote-User"


@unittest.skipIf(TestClient is None, "web stack not installed (run in the server image)")
class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from server import build_web
        cls.tmp = tempfile.TemporaryDirectory()
        web = os.path.join(cls.tmp.name, "web")
        build_web.main(web)
        os.environ.update(PUZZLE_STORE=os.path.join(cls.tmp.name, "store"), PUZZLE_WEB=web, AUTH_HEADER=HEADER,
                          PUZZLE_ORIGIN="http://testserver",
                          PUZZLE_MODEL=os.environ.get("PUZZLE_MODEL", os.path.join(ROOT, "data")))
        from server import app as app_mod
        cls.app_mod = app_mod
        cls.anonymous = TestClient(app_mod.app)                       # what a request without the proxy's header is
        cls.client = TestClient(app_mod.app, headers={HEADER: "emilie"})   # what the proxy lets through
        t = time.time()
        while app_mod.workshop.status != "ready" and time.time() - t < 300:
            time.sleep(0.5)
        print(f"\n  workshop ready in {time.time() - t:.0f} s")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_1_cache_and_security_headers(self):
        c = self.client
        r = c.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["cache-control"], "no-cache")
        self.assertIn("script-src 'self'", r.headers["content-security-policy"])
        asset = next(x for x in os.listdir(os.path.join(os.environ["PUZZLE_WEB"], "assets")) if x.startswith("demo."))
        self.assertIn(f"/assets/{asset}", r.text)                       # the page references the hashed file
        r = c.get(f"/assets/{asset}")
        self.assertEqual(r.headers["cache-control"], "public, max-age=31536000, immutable")
        self.assertEqual(c.get("/assets/nope.js").status_code, 404)
        r = c.get("/atelier", follow_redirects=False)
        self.assertEqual((r.status_code, r.headers["location"]), (308, "/atelier/"))
        r = c.get("/atelier/")
        self.assertEqual(r.headers["cache-control"], "no-cache")
        self.assertIn(open(os.path.join(os.environ["PUZZLE_WEB"], "VERSION")).read().strip(), r.text)
        r = self.anonymous.get("/api/state")
        self.assertEqual((r.status_code, r.headers["cache-control"]), (401, "no-store"))
        self.assertEqual(c.post("/api/undo", json={}, headers={"Origin": "https://evil.example"}).status_code, 403)

    def test_2_sign_in_header(self):
        """The proxy's header is the sign-in: every route of the API but the health check refuses a request without it."""
        a, c = self.anonymous, self.client
        self.assertEqual(a.get("/api/health").status_code, 200)
        self.assertEqual(a.get("/").status_code, 200)
        self.assertEqual(c.get("/api/state").status_code, 200)
        self.assertEqual(a.get("/api/me").json()["logged"], False)
        self.assertEqual(c.get("/api/me").json()["logged"], True)
        for method, path in (("GET", "/api/state"), ("GET", "/api/placed"), ("GET", "/api/diag"), ("POST", "/api/answer"),
                             ("POST", "/api/undo"), ("POST", "/api/remove"), ("POST", "/api/manual"), ("POST", "/api/photo"),
                             ("GET", "/%61pi/state"), ("GET", "/api//state")):        # encoded or doubled: the router decides
            self.assertIn(a.request(method, path, content=b"{}").status_code, (401, 404), (method, path))
        self.assertEqual(a.get("/%61pi/state").status_code, 401)
        self.assertEqual(a.get("/api/state", headers={HEADER: ""}).status_code, 401)   # an empty value is no account
        self.app_mod.AUTH_HEADER = ""                                      # no header configured: closed...
        try:
            self.assertEqual(a.get("/api/state").status_code, 401)
            self.app_mod.OPEN = True                                       # ...unless open on purpose (local development)
            self.assertEqual(a.get("/api/state").status_code, 200)
        finally:
            self.app_mod.AUTH_HEADER, self.app_mod.OPEN = HEADER.lower(), False

    def test_2b_no_sign_in_configured_refuses_to_start(self):
        """A production overlay that forgets AUTH_HEADER stops the server instead of opening the workshop."""
        import subprocess
        env = {k: v for k, v in os.environ.items() if k not in ("AUTH_HEADER", "PUZZLE_OPEN")}
        r = subprocess.run([sys.executable, "-c", "import server.app"], cwd=ROOT, env=env, capture_output=True, text=True,
                           timeout=120)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("AUTH_HEADER is not set", r.stdout + r.stderr)

    def test_3_answers_undo_duplicates(self):
        c = self.client
        s = c.get("/api/state").json()
        self.assertEqual(s["status"], "ready")
        p = s["proposal"]
        wave = {(x["cell"], x["candidates"][0]["piece"]) for x in json.load(open(os.path.join(ROOT, "reports", "wave_1.json")))["proposals"]} \
            if os.path.exists(os.path.join(ROOT, "reports", "wave_1.json")) else None
        if wave:
            self.assertIn((p["cell"], p["piece"]), wave)
        # stale proposal
        r = c.post("/api/answer", json=dict(event_id="e-stale", proposal_id="nope", verdict="fits"))
        self.assertEqual(r.status_code, 409)
        # does not fit -> put-back banner, next candidate
        r = c.post("/api/answer", json=dict(event_id="e1", proposal_id=p["id"], verdict="does_not_fit"))
        self.assertEqual(r.status_code, 200)
        s1 = r.json()
        self.assertEqual(s1["put_back"]["piece"], p["piece"])
        self.assertNotEqual((s1["proposal"]["cell"], s1["proposal"]["piece"]), (p["cell"], p["piece"]))
        # the same event sent again (network retry) is not counted twice
        r = c.post("/api/answer", json=dict(event_id="e1", proposal_id=p["id"], verdict="does_not_fit"))
        self.assertTrue(r.json().get("duplicate"))
        journal_path = os.path.join(os.environ["PUZZLE_STORE"], "journal.jsonl")
        self.assertEqual(len(open(journal_path).read().splitlines()), 1)
        # undo -> back to the first proposal
        r = c.post("/api/undo", json=dict(event_id="u1", target=s1["undo"]["seq"]))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["proposal"]["id"], p["id"])
        # fits -> one more piece placed
        r = c.post("/api/answer", json=dict(event_id="e2", proposal_id=p["id"], verdict="fits"))
        s2 = r.json()
        self.assertEqual(s2["counts"]["black_placed"], 1)
        self.assertIn(p["piece"], s2["placed_pieces"])
        self.assertNotEqual(s2["proposal"]["piece"], p["piece"])
        self.assertLess(s2["compute_s"], 10)
        # a restarted server rebuilds exactly the same state from the journal
        from server.workshop import Workshop
        w = Workshop(os.environ["PUZZLE_MODEL"], os.environ["PUZZLE_STORE"], "test")
        t = time.time()
        while w.status != "ready" and time.time() - t < 300:
            time.sleep(0.5)
        self.assertEqual(w.payload()["proposal"]["id"], s2["proposal"]["id"])

    def test_4_photo_checks(self):
        r = self.client.post("/api/photo", content=b"not a jpeg", headers={"Content-Type": "image/jpeg"})
        self.assertEqual(r.status_code, 415)
        os.environ["PUZZLE_RECALIBRATE"] = os.path.join(ROOT, "tests", "stub_recalibrate.py")
        ws = self.app_mod.workshop

        def wait():
            t = time.time()
            while ws.recal and ws.recal["state"] == "running" and time.time() - t < 300:
                time.sleep(0.5)
            return self.client.get("/api/state").json()

        # a rejected photo: reported to the page with its reason, recorded in the journal, model unchanged
        r = self.client.post("/api/photo", content=b"\xff\xd8\xff\xe0REJECT", headers={"Content-Type": "image/jpeg"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["recalibration"]["state"], "running")
        self.assertEqual(self.client.post("/api/photo", content=b"\xff\xd8\xff\xe0x", headers={"Content-Type": "image/jpeg"}).status_code, 409)
        s = wait()
        self.assertEqual((s["recalibration"]["state"], s["recalibration"]["reason"]), ("rejected", "cells"))
        self.assertEqual(ws.events[-1]["type"], "recalibration_failed")
        model_before = ws.model_dir
        # an accepted photo: the workshop switches to the new model, the journal says so, proposals go on
        r = self.client.post("/api/photo", content=b"\xff\xd8\xff\xe0" + b"0" * 100, headers={"Content-Type": "image/jpeg"})
        self.assertEqual(r.status_code, 200)
        s = wait()
        self.assertEqual(s["recalibration"]["state"], "ok")
        self.assertEqual(ws.events[-1]["type"], "recalibration")
        self.assertNotEqual(ws.model_dir, model_before)
        self.assertTrue(ws.model_dir.startswith(os.environ["PUZZLE_STORE"]))
        self.assertIsNotNone(s["proposal"])
        self.assertEqual(ws._active_model(), ws.model_dir)          # what a restart would load

    def test_6_remove_and_manual(self):
        """Take out a placed piece (with the put-back banner), undo it, place a piece by hand."""
        c = self.client
        lst = c.get("/api/placed").json()["placed"]
        self.assertEqual(len(lst), 1)                                       # the piece placed in test_3
        x = lst[0]
        n0 = c.get("/api/state").json()["counts"]["black_placed"]
        self.assertEqual(c.post("/api/remove", json=dict(event_id="r0", target=x["seq"], reason="nope")).status_code, 400)
        self.assertEqual(c.post("/api/remove", json=dict(event_id="r0", target=99999, reason="wrong")).status_code, 409)
        r = c.post("/api/remove", json=dict(event_id="r1", target=x["seq"], reason="wrong"))
        self.assertEqual(r.status_code, 200)
        s = r.json()
        self.assertEqual(s["counts"]["black_placed"], n0 - 1)
        self.assertNotIn(x["piece"], s["placed_pieces"])
        self.assertEqual((s["put_back"]["piece"], s["put_back"]["cell"], s["put_back"]["remove"]), (x["piece"], x["cell"], True))
        self.assertEqual(s["put_back"]["check"], [])
        self.assertFalse(s["needs_photo"])
        self.assertNotEqual((s["proposal"]["cell"], s["proposal"]["piece"]), (x["cell"], x["piece"]))   # excluded now
        self.assertTrue(c.post("/api/remove", json=dict(event_id="r1", target=x["seq"], reason="wrong")).json().get("duplicate"))
        self.assertEqual(c.get("/api/placed").json()["placed"], [])
        # undo of the removal: placed again
        self.assertEqual(s["undo"]["type"], "remove")
        s = c.post("/api/undo", json=dict(event_id="u-r1", target=s["undo"]["seq"])).json()
        self.assertEqual(s["counts"]["black_placed"], n0)
        # taken out for another reason, then placed again by hand
        s = c.post("/api/remove", json=dict(event_id="r2", target=x["seq"], reason="other")).json()
        self.assertEqual(s["counts"]["black_placed"], n0 - 1)
        r = c.post("/api/manual", json=dict(event_id="m0", cell=x["cell"], piece=x["piece"]))
        self.assertEqual(r.status_code, 200)
        pv = r.json()["preview"]
        self.assertEqual(sorted(ch["rotation"] for ch in pv["choices"]), [0, 90, 180, 270])
        self.assertEqual(c.get("/api/state").json()["counts"]["black_placed"], n0 - 1)      # a preview writes nothing
        self.assertEqual(c.post("/api/manual", json=dict(event_id="m1", cell="L99-C1", piece=x["piece"])).status_code, 400)
        self.assertEqual(c.post("/api/manual", json=dict(event_id="m1", cell=x["cell"], piece="Z001")).status_code, 400)
        r = c.post("/api/manual", json=dict(event_id="m1", cell="L1-C1", piece=x["piece"]))      # frame corner, filled
        self.assertEqual((r.status_code, r.json()["error"]), (409, "cell_filled"))
        s = c.post("/api/manual", json=dict(event_id="m2", cell=x["cell"], piece=x["piece"], rotation=pv["choices"][0]["rotation"])).json()
        self.assertEqual(s["counts"]["black_placed"], n0)
        self.assertIn(x["piece"], s["placed_pieces"])
        self.assertEqual(s["undo"]["type"], "manual")
        r = c.post("/api/manual", json=dict(event_id="m3", cell=x["cell"], piece=x["piece"]))
        self.assertEqual((r.status_code, r.json()["error"]), (409, "piece_placed"))
        self.assertTrue(c.get("/api/placed").json()["placed"][0]["manual"])

    def test_7_lift_exclusions(self):
        """Forget the failed tries: the excluded pair may be proposed again; undoable; nothing to lift is stale."""
        c = self.client
        p = c.get("/api/state").json()["proposal"]
        s = c.post("/api/answer", json=dict(event_id="l0", proposal_id=p["id"], verdict="does_not_fit")).json()
        n = s["counts"]["excluded_left"]
        self.assertGreaterEqual(n, 1)
        r = c.post("/api/lift", json=dict(event_id="l1"))
        self.assertEqual(r.status_code, 200)
        s = r.json()
        self.assertEqual(s["counts"]["excluded_left"], 0)
        self.assertEqual((s["undo"]["type"], s["undo"]["count"]), ("lift_exclusions", n))
        self.assertIsNone(s["put_back"])
        self.assertEqual((s["proposal"]["cell"], s["proposal"]["piece"]), (p["cell"], p["piece"]))   # proposed again
        self.assertTrue(c.post("/api/lift", json=dict(event_id="l1")).json().get("duplicate"))
        self.assertEqual(c.post("/api/lift", json=dict(event_id="l2")).status_code, 409)              # nothing left to lift
        s = c.post("/api/undo", json=dict(event_id="u-l1", target=s["undo"]["seq"])).json()
        self.assertEqual(s["counts"]["excluded_left"], n)
        self.assertEqual(self.anonymous.post("/api/lift", json=dict(event_id="l3")).status_code, 401)

    def test_5_public_limits(self):
        """What a request without the proxy's header can do: no oversized body is read, nothing of the API answers."""
        c = self.anonymous
        big = b"{" + b" " * (70 * 1024) + b"}"
        self.assertEqual(c.post("/api/client-log", content=big).status_code, 413)
        chunked = iter([b"{", b" " * (70 * 1024), b"}"])                # no Content-Length: read and abandoned at 64 KB
        self.assertEqual(c.post("/api/client-log", content=chunked).status_code, 400)
        self.assertEqual(c.post("/api/photo", content=b"\xff\xd8\xff" + b"0" * 100).status_code, 401)
        for p in ("/api/state", "/api/diag"):
            self.assertEqual(c.get(p).status_code, 401)
        self.assertEqual(c.put("/api/state").status_code, 405)

    def test_8_browser_errors_are_logged(self):
        with self.assertLogs(self.app_mod.log, level="WARNING") as logs:
            r = self.anonymous.post("/api/client-log", json=dict(message="boom", where="app.js:1", page="v"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual([x.error for x in logs.records if getattr(x, "ev", "") == "client_error"], ["boom"])

    def test_9_scripts_only_look_up_existing_elements(self):
        """A button removed from the page but still looked up by the script stops it there (the menu did not open)."""
        for folder in os.listdir(os.path.join(ROOT, "web")):
            page, script = (os.path.join(ROOT, "web", folder, f) for f in ("index.html", "app.js"))
            if not os.path.isfile(script):
                continue
            with open(page, encoding="utf-8") as f, open(script, encoding="utf-8") as g:
                html, js = f.read(), g.read()
            missing = sorted(i for i in set(re.findall(r'\$\("#([\w-]+)"\)', js)) if f'id="{i}"' not in html)
            self.assertEqual(missing, [], folder)


if __name__ == "__main__":
    unittest.main()
