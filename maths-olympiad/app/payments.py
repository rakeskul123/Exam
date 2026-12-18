"""Payment rules, independent of any one gateway.

Providers (OLYMPIAD_PAYMENT_PROVIDER):
  test      fake checkout button, no money moves. Refused in production.
  razorpay  live gateway. A payment becomes 'paid' ONLY when we have proof from Razorpay itself:
              - the HMAC-signed checkout response AND a server-side re-fetch of the payment, or
              - a webhook whose HMAC signature verifies.
            Both paths check order id, amount and currency, and both funnel into the idempotent `settle`.
"""
import logging
import secrets
import sqlite3

from . import clock, config, db, razorpay

log = logging.getLogger("olympiad.payments")
PAID_EVENTS = {"payment.captured", "order.paid"}


def provider() -> str:
    return config.PAYMENT_PROVIDER


def amount_minor(pay) -> int:
    """Fees are stored in whole currency units; Razorpay wants paise."""
    return pay["amount"] * 100


def start_payment(conn, registration_id: int, amount: int) -> int:
    """Create (or reuse) the open payment for a registration. Returns payment id."""
    open_payment = conn.execute(
        "SELECT id, provider FROM payments WHERE registration_id = ? AND status = 'created'", (registration_id,)
    ).fetchone()
    if open_payment and open_payment["provider"] == provider():
        return open_payment["id"]
    if open_payment:  # provider was switched since it was created: retire the stale one
        conn.execute("UPDATE payments SET status='failed' WHERE id = ?", (open_payment["id"],))
    ref = f"TEST-{secrets.token_hex(5).upper()}" if provider() == "test" else None  # razorpay order is made lazily
    cur = conn.execute(
        "INSERT INTO payments (registration_id, amount, provider, provider_ref, created_at) VALUES (?,?,?,?,?)",
        (registration_id, amount, provider(), ref, clock.now_str()),
    )
    return cur.lastrowid


def settle(payment_id: int, success: bool, provider_payment_id: str | None = None) -> bool:
    """Mark a 'created' payment paid/failed. Idempotent: returns False if it was already settled."""
    try:
        with db.transaction() as conn:
            pay = conn.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()
            if not pay or pay["status"] != "created":
                return False
            if success:
                conn.execute("UPDATE payments SET status='paid', paid_at=?, provider_payment_id=? WHERE id=?",
                             (clock.now_str(), provider_payment_id, payment_id))
                conn.execute("UPDATE registrations SET status='paid' WHERE id=?", (pay["registration_id"],))
            else:
                conn.execute("UPDATE payments SET status='failed' WHERE id=?", (payment_id,))
            return True
    except sqlite3.IntegrityError:
        log.warning("Gateway payment %s was already used to settle another payment; ignoring replay", provider_payment_id)
        return False


# --- Razorpay -----------------------------------------------------------------------------------------------
def ensure_order(pay) -> str:
    """Create the Razorpay order once per payment (reused on page reloads). Raises razorpay.GatewayError."""
    if pay["provider_ref"]:
        return pay["provider_ref"]
    order_id = razorpay.create_order(amount_minor(pay), receipt=f"pay_{pay['id']}",
                                     notes={"payment_id": str(pay["id"]), "exam_id": str(pay["exam_id"])})
    with db.transaction() as conn:  # if two tabs raced, the first order wins; the spare is simply never paid
        conn.execute("UPDATE payments SET provider_ref = ? WHERE id = ? AND provider_ref IS NULL", (order_id, pay["id"]))
        return conn.execute("SELECT provider_ref FROM payments WHERE id = ?", (pay["id"],)).fetchone()[0]


def _gateway_confirms(pay, gateway_payment: dict) -> bool:
    """Does what Razorpay says match what we asked for? Capture it first if it is only authorised."""
    if (gateway_payment.get("order_id") != pay["provider_ref"] or gateway_payment.get("amount") != amount_minor(pay)
            or gateway_payment.get("currency") != config.CURRENCY_CODE):
        log.warning("Payment %s: gateway order/amount/currency mismatch", pay["id"])
        return False
    if gateway_payment.get("status") == "authorized":
        gateway_payment = razorpay.capture_payment(gateway_payment["id"], amount_minor(pay))
    return gateway_payment.get("status") == "captured"


def verify_checkout(pay, order_id: str, payment_id: str, signature: str) -> bool:
    """The browser says it paid. Believe it only after the signature AND the gateway agree.
    Returns True when the payment is (now) paid. Raises razorpay.GatewayError if Razorpay is unreachable."""
    if pay["status"] == "paid":
        return True
    if (pay["provider"] != "razorpay" or not pay["provider_ref"] or order_id != pay["provider_ref"]
            or not razorpay.valid_checkout_signature(order_id, payment_id, signature)):
        log.warning("Payment %s: checkout verification rejected (bad order or signature)", pay["id"])
        return False
    if not _gateway_confirms(pay, razorpay.fetch_payment(payment_id)):
        return False
    settle(pay["id"], True, payment_id)
    return db.one("SELECT status FROM payments WHERE id = ?", (pay["id"],))["status"] == "paid"


def handle_razorpay_event(event: dict) -> bool:
    """Process an already signature-verified webhook event. Returns True if a payment was settled."""
    if event.get("event") not in PAID_EVENTS:
        return False  # e.g. payment.failed: the student may retry inside the same order, so we do not fail it
    entity = ((event.get("payload") or {}).get("payment") or {}).get("entity") or {}
    if entity.get("status") != "captured":
        return False
    pay = db.one("SELECT * FROM payments WHERE provider = 'razorpay' AND provider_ref = ?", (entity.get("order_id"),))
    if not pay:
        log.warning("Webhook for unknown order %s", entity.get("order_id"))
        return False
    if pay["status"] != "created" or not _gateway_confirms(pay, entity):
        return False
    return settle(pay["id"], True, entity.get("id"))
