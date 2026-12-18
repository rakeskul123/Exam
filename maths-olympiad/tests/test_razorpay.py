"""Live-gateway (Razorpay) behaviour against an in-process fake of Razorpay's API."""
import hashlib
import hmac
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, db, main, razorpay

from .helpers import Site, make_exam, new_admin, new_student

KEY_ID, KEY_SECRET, WH_SECRET = "rzp_test_abc123", "key-secret-DO-NOT-LEAK", "webhook-secret"


class FakeRazorpay:
    """Just enough of api.razorpay.com: orders, fetch payment, capture."""

    def __init__(self):
        self.orders, self.payments, self.calls, self.down = {}, {}, [], False

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path))
        if self.down:
            raise httpx.ConnectError("boom")
        assert request.headers["authorization"].startswith("Basic ")   # server-side auth is always sent
        assert request.url.scheme == "https"
        path = request.url.path
        if request.method == "POST" and path == "/v1/orders":
            body = json.loads(request.content)
            order = {"id": f"order_FAKE{len(self.orders):06d}", **body}
            self.orders[order["id"]] = order
            return httpx.Response(200, json=order)
        parts = path.split("/")  # ['', 'v1', 'payments', id, ('capture')]
        if parts[2:3] == ["payments"] and parts[3] in self.payments:
            pay = self.payments[parts[3]]
            if request.method == "POST" and parts[4:] == ["capture"]:
                pay["status"] = "captured"
            return httpx.Response(200, json=pay)
        return httpx.Response(404, json={"error": {"description": "not found"}})

    def add_payment(self, order_id, amount, *, status="captured", currency="INR", pid="pay_FAKE000001"):
        self.payments[pid] = {"id": pid, "order_id": order_id, "amount": amount, "currency": currency, "status": status}
        return pid


@pytest.fixture
def gw(monkeypatch):
    fake = FakeRazorpay()
    for name, value in dict(PAYMENT_PROVIDER="razorpay", RAZORPAY_KEY_ID=KEY_ID, RAZORPAY_KEY_SECRET=KEY_SECRET,
                            RAZORPAY_WEBHOOK_SECRET=WH_SECRET).items():
        monkeypatch.setattr(config, name, value)
    monkeypatch.setattr(razorpay, "client", lambda: httpx.Client(
        base_url=razorpay.API_BASE, auth=(KEY_ID, KEY_SECRET), transport=httpx.MockTransport(fake.handler)))
    return fake


def sign(order_id, payment_id, secret=KEY_SECRET):
    return hmac.new(secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()


def begin(gw, fee=199, email="kid@example.com"):
    """Student registers and lands on checkout. Returns (student, payment row, order id)."""
    admin = new_admin() if not db.one("SELECT 1 AS x FROM users WHERE role='admin'") else None
    exam_id = db.one("SELECT id FROM exams")["id"] if db.one("SELECT id FROM exams") else make_exam(admin, fee=fee)
    kid = new_student(email, 8, f"Student {email.split('@')[0]}")
    page = kid.post(f"/exams/{exam_id}/register")
    pay = db.one("SELECT * FROM payments WHERE id = (SELECT MAX(id) FROM payments)")
    return kid, pay, db.one("SELECT provider_ref FROM payments WHERE id = ?", (pay["id"],))["provider_ref"], page


def verify(kid, pay, order_id, payment_id, signature):
    return kid.post(f"/pay/{pay['id']}/verify", razorpay_order_id=order_id, razorpay_payment_id=payment_id, razorpay_signature=signature)


def status(pay_id):
    return db.one("SELECT status FROM payments WHERE id = ?", (pay_id,))["status"]


def webhook(body: dict | bytes, signature="auto", secret=WH_SECRET):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    sig = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest() if signature == "auto" else signature
    headers = {"X-Razorpay-Signature": sig} if sig is not None else {}
    return TestClient(main.app).post("/webhooks/razorpay", content=raw, headers=headers)  # fresh client: no session, no CSRF


def captured_event(order_id, payment_id, amount=19900, event="payment.captured"):
    return {"event": event, "payload": {"payment": {"entity": {"id": payment_id, "order_id": order_id, "amount": amount,
                                                                  "currency": "INR", "status": "captured"}}}}


# --- checkout page ------------------------------------------------------------------------------------------
def test_checkout_creates_one_order_and_never_leaks_the_secret(gw):
    kid, pay, order_id, page = begin(gw)
    assert order_id.startswith("order_FAKE") and gw.orders[order_id]["amount"] == 19900 and gw.orders[order_id]["currency"] == "INR"
    assert KEY_ID in page.text and order_id in page.text and "checkout.razorpay.com" in page.text
    assert KEY_SECRET not in page.text and WH_SECRET not in page.text
    assert "TEST keys" in page.text                      # rzp_test_ key => visible warning banner
    assert page.headers["cache-control"] == "no-store"
    kid.get(f"/pay/{pay['id']}")                        # reload
    assert len(gw.orders) == 1, "reloading must reuse the order"
    assert "simulate" not in page.text.lower()


def test_checkout_survives_gateway_outage_with_a_friendly_message(gw):
    gw.down = True
    kid, pay, order_id, page = begin(gw)
    assert order_id is None and "temporarily unavailable" in page.text and status(pay["id"]) == "created"


# --- browser-reported success ------------------------------------------------------------------------------
def test_verified_checkout_marks_paid(gw):
    kid, pay, order_id, _ = begin(gw)
    pid = gw.add_payment(order_id, 19900)
    assert "You are registered" in verify(kid, pay, order_id, pid, sign(order_id, pid)).text
    row = db.one("SELECT * FROM payments")
    assert row["status"] == "paid" and row["provider_payment_id"] == pid
    assert db.one("SELECT status FROM registrations")["status"] == "paid"
    assert "You are registered" in verify(kid, pay, order_id, pid, sign(order_id, pid)).text   # double submit is harmless


def test_authorised_only_payment_is_captured_first(gw):
    kid, pay, order_id, _ = begin(gw)
    pid = gw.add_payment(order_id, 19900, status="authorized")
    verify(kid, pay, order_id, pid, sign(order_id, pid))
    assert ("POST", f"/v1/payments/{pid}/capture") in gw.calls and status(pay["id"]) == "paid"


@pytest.mark.parametrize("tamper", ["bad_signature", "wrong_secret", "amount_mismatch", "currency_mismatch", "other_order", "not_captured"])
def test_forged_or_mismatched_checkout_is_rejected(gw, tamper):
    kid, pay, order_id, _ = begin(gw)
    amount, currency, status_, gw_order = 19900, "INR", "captured", order_id
    sig_secret, sig = KEY_SECRET, None
    if tamper == "amount_mismatch":
        amount = 100                                    # paid Rs 1 against a Rs 199 order
    elif tamper == "currency_mismatch":
        currency = "USD"
    elif tamper == "other_order":
        gw_order = "order_SOMEONEELSE1"                 # real, signed payment, but for a different order
    elif tamper == "not_captured":
        status_ = "failed"
    elif tamper == "wrong_secret":
        sig_secret = "attacker-guess"
    pid = gw.add_payment(gw_order, amount, status=status_, currency=currency)
    resp = verify(kid, pay, order_id, pid, "deadbeef" if tamper == "bad_signature" else sign(order_id, pid, sig_secret))
    assert "could not verify" in resp.text and status(pay["id"]) == "created"
    assert db.one("SELECT status FROM registrations")["status"] == "pending"


def test_cannot_reuse_someone_elses_payment_proof(gw):
    alice, alice_pay, alice_order, _ = begin(gw, email="alice@example.com")
    pid = gw.add_payment(alice_order, 19900)
    bob = new_student("bob@example.com", 8, "Bob")
    bob.post(f"/exams/{db.one('SELECT id FROM exams')['id']}/register")
    bob_pay = db.one("SELECT * FROM payments WHERE id = (SELECT MAX(id) FROM payments)")
    assert bob_pay["id"] != alice_pay["id"]
    # Bob replays Alice's genuine proof against his own payment
    resp = verify(bob, bob_pay, alice_order, pid, sign(alice_order, pid))
    assert "could not verify" in resp.text and status(bob_pay["id"]) == "created"
    # And cannot even open Alice's payment
    assert verify(bob, alice_pay, alice_order, pid, sign(alice_order, pid)).status_code == 404


def test_path_injection_in_payment_id_never_reaches_the_gateway(gw):
    kid, pay, order_id, _ = begin(gw)
    evil = "../orders"
    verify(kid, pay, order_id, evil, sign(order_id, evil))        # even a correctly signed value is refused
    assert status(pay["id"]) == "created"
    assert not [c for c in gw.calls if c[0] == "GET"], "no GET should have been made with an unvalidated id"


def test_gateway_outage_during_verify_is_recovered_by_webhook(gw):
    kid, pay, order_id, _ = begin(gw)
    pid = gw.add_payment(order_id, 19900)
    gw.down = True
    assert "confirmed automatically" in verify(kid, pay, order_id, pid, sign(order_id, pid)).text
    assert status(pay["id"]) == "created"
    assert webhook(captured_event(order_id, pid)).status_code == 200
    assert status(pay["id"]) == "paid"


# --- webhook ------------------------------------------------------------------------------------------------
def test_webhook_settles_payment_idempotently_without_csrf_or_session(gw):
    kid, pay, order_id, _ = begin(gw)
    for _ in range(2):                                     # Razorpay retries: second delivery must be a no-op
        assert webhook(captured_event(order_id, "pay_FAKE000009")).status_code == 200
    assert status(pay["id"]) == "paid"
    assert db.one("SELECT COUNT(*) AS n FROM payments WHERE status='paid'")["n"] == 1


@pytest.mark.parametrize("sig", [None, "", "deadbeef"])
def test_webhook_with_missing_or_bad_signature_is_rejected(gw, sig):
    kid, pay, order_id, _ = begin(gw)
    assert webhook(captured_event(order_id, "pay_FAKE000009"), signature=sig).status_code == 400
    assert status(pay["id"]) == "created"


def test_webhook_signed_with_wrong_secret_is_rejected(gw):
    kid, pay, order_id, _ = begin(gw)
    assert webhook(captured_event(order_id, "pay_FAKE000009"), secret="not-the-secret").status_code == 400
    assert status(pay["id"]) == "created"


def test_signature_must_cover_the_exact_raw_bytes(gw):
    kid, pay, order_id, _ = begin(gw)
    body = json.dumps(captured_event(order_id, "pay_FAKE000009")).encode()
    sig = hmac.new(WH_SECRET.encode(), body, hashlib.sha256).hexdigest()
    assert webhook(body + b" ", signature=sig).status_code == 400   # one extra byte breaks it
    assert status(pay["id"]) == "created"


def test_webhook_ignores_wrong_amount_unknown_order_and_non_payment_events(gw):
    kid, pay, order_id, _ = begin(gw)
    assert webhook(captured_event(order_id, "pay_FAKE000009", amount=100)).status_code == 200
    assert webhook(captured_event("order_UNKNOWN1234", "pay_FAKE000009")).status_code == 200
    assert webhook(captured_event(order_id, "pay_FAKE000009", event="payment.failed")).status_code == 200
    assert webhook({"event": "refund.created", "payload": {}}).status_code == 200
    assert status(pay["id"]) == "created"
    assert webhook(b"not json", signature="auto").status_code == 400


def test_one_gateway_payment_cannot_settle_two_payments(gw):
    kid, pay, order_id, _ = begin(gw, email="a@example.com")
    bob = new_student("b@example.com", 8, "Bob")
    bob.post(f"/exams/{db.one('SELECT id FROM exams')['id']}/register")
    bob_pay = db.one("SELECT * FROM payments WHERE id = (SELECT MAX(id) FROM payments)")
    bob_order = db.one("SELECT provider_ref FROM payments WHERE id = ?", (bob_pay["id"],))["provider_ref"]
    webhook(captured_event(order_id, "pay_FAKE000009"))
    webhook(captured_event(bob_order, "pay_FAKE000009"))     # same gateway payment id, different order
    assert status(pay["id"]) == "paid" and status(bob_pay["id"]) == "created"


# --- the fake checkout must not exist in live mode ------------------------------------------------------------
def test_test_checkout_endpoint_is_disabled_with_a_live_provider(gw):
    kid, pay, order_id, _ = begin(gw)
    assert kid.post(f"/pay/{pay['id']}/complete", outcome="success").status_code == 404
    assert status(pay["id"]) == "created" and db.one("SELECT status FROM registrations")["status"] == "pending"


def test_switching_provider_retires_the_stale_test_payment(monkeypatch):
    admin = new_admin()
    exam_id = make_exam(admin)
    kid = new_student()
    kid.post(f"/exams/{exam_id}/register")                       # created under the test provider
    old = db.one("SELECT id, provider FROM payments")
    assert old["provider"] == "test"
    monkeypatch.setattr(config, "PAYMENT_PROVIDER", "razorpay")
    assert kid.get(f"/pay/{old['id']}", follow=False).headers["location"] == f"/exams/{exam_id}"
    kid.post(f"/exams/{exam_id}/register", follow=False)
    rows = db.query("SELECT provider, status FROM payments ORDER BY id")
    assert [(r["provider"], r["status"]) for r in rows] == [("test", "failed"), ("razorpay", "created")]


# --- startup safety & transport -----------------------------------------------------------------------------
def test_startup_refuses_incomplete_or_unsafe_config(monkeypatch):
    monkeypatch.setattr(config, "PAYMENT_PROVIDER", "razorpay")
    monkeypatch.setattr(config, "RAZORPAY_KEY_ID", KEY_ID)
    with pytest.raises(RuntimeError, match="RAZORPAY_KEY_SECRET.*RAZORPAY_WEBHOOK_SECRET"):
        config.validate()
    monkeypatch.setattr(config, "PAYMENT_PROVIDER", "paypal")
    with pytest.raises(RuntimeError, match="must be 'test' or 'razorpay'"):
        config.validate()

    monkeypatch.setattr(config, "ENV", "production")
    monkeypatch.setattr(config, "PAYMENT_PROVIDER", "test")
    with pytest.raises(RuntimeError, match="fake checkout.*HTTPS_ONLY.*OLYMPIAD_SECRET"):
        config.validate()

    monkeypatch.setattr(config, "PAYMENT_PROVIDER", "razorpay")
    monkeypatch.setattr(config, "RAZORPAY_KEY_SECRET", KEY_SECRET)
    monkeypatch.setattr(config, "RAZORPAY_WEBHOOK_SECRET", WH_SECRET)
    monkeypatch.setattr(config, "HTTPS_ONLY", True)
    monkeypatch.setenv("OLYMPIAD_SECRET", "x" * 32)
    with pytest.raises(RuntimeError, match="TEST key"):
        config.validate()
    monkeypatch.setattr(config, "RAZORPAY_KEY_ID", "rzp_live_abc123")
    config.validate()                                              # a correct production config passes


def test_https_enforced_with_hsts_and_csp(monkeypatch):
    plain = Site().client.get("/login")
    assert "checkout.razorpay.com" in plain.headers["content-security-policy"] and "frame-ancestors" in plain.headers["content-security-policy"]
    assert "strict-transport-security" not in plain.headers
    monkeypatch.setattr(config, "HTTPS_ONLY", True)
    secure_app = main.create_app()
    http = TestClient(secure_app, base_url="http://shop.example.com").get("/login", follow_redirects=False)
    assert http.status_code == 307 and http.headers["location"].startswith("https://shop.example.com")
    https = TestClient(secure_app, base_url="https://shop.example.com").get("/login")
    assert https.status_code == 200 and "max-age=31536000" in https.headers["strict-transport-security"]
