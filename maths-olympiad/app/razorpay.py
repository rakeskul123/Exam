"""Razorpay gateway client: HTTPS calls and signature maths only. No business rules live here.

Card data never touches this server: the browser talks to Razorpay's hosted checkout. We only
  1. create an order (server -> Razorpay, TLS with certificate verification, basic auth),
  2. verify HMAC-SHA256 signatures (checkout response and webhooks),
  3. re-fetch the payment from Razorpay before trusting anything the browser tells us.
"""
import hashlib
import hmac
import logging
import re

import httpx

from . import config

API_BASE = "https://api.razorpay.com/v1"  # https only, fixed: never configurable
log = logging.getLogger("olympiad.razorpay")
PAYMENT_ID_RE = re.compile(r"pay_[A-Za-z0-9]{6,40}")
ORDER_ID_RE = re.compile(r"order_[A-Za-z0-9]{6,40}")


class GatewayError(Exception):
    """The gateway failed or refused. The message is safe to show to a user."""


def client() -> httpx.Client:
    """One place that builds the HTTP client (tests swap this for a mock transport)."""
    return httpx.Client(base_url=API_BASE, auth=(config.RAZORPAY_KEY_ID, config.RAZORPAY_KEY_SECRET),
                        timeout=10.0, follow_redirects=False)


def is_test_mode() -> bool:
    return config.RAZORPAY_KEY_ID.startswith("rzp_test_")


# --- signatures ---------------------------------------------------------------------------------------------
def _hmac_hex(message: bytes, secret: str) -> str:
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def valid_checkout_signature(order_id: str, payment_id: str, signature: str) -> bool:
    expected = _hmac_hex(f"{order_id}|{payment_id}".encode(), config.RAZORPAY_KEY_SECRET)
    return hmac.compare_digest(expected, signature or "")


def valid_webhook_signature(raw_body: bytes, signature: str) -> bool:
    """`raw_body` must be the exact bytes received: re-serialised JSON will not match."""
    if not config.RAZORPAY_WEBHOOK_SECRET:
        return False
    return hmac.compare_digest(_hmac_hex(raw_body, config.RAZORPAY_WEBHOOK_SECRET), signature or "")


# --- API calls ----------------------------------------------------------------------------------------------
def _call(method: str, path: str, **kwargs) -> dict:
    try:
        with client() as http:
            response = http.request(method, path, **kwargs)
    except httpx.HTTPError as exc:
        log.error("Razorpay %s %s failed: %s", method, path, type(exc).__name__)
        raise GatewayError("The payment service is temporarily unavailable. Please try again in a moment.") from exc
    if response.status_code >= 400:
        log.error("Razorpay %s %s -> HTTP %s", method, path, response.status_code)  # body may echo request data
        raise GatewayError("The payment service rejected the request. Please try again or contact support.")
    return response.json()


def create_order(amount_minor: int, receipt: str, notes: dict[str, str]) -> str:
    order = _call("POST", "/orders", json={"amount": amount_minor, "currency": config.CURRENCY_CODE,
                                            "receipt": receipt, "notes": notes})
    return order["id"]


def _checked_payment_id(payment_id: str) -> str:
    """The id comes from the browser and goes into a URL path: allow only Razorpay's own format."""
    if not PAYMENT_ID_RE.fullmatch(payment_id or ""):
        raise GatewayError("Invalid payment reference.")
    return payment_id


def fetch_payment(payment_id: str) -> dict:
    return _call("GET", f"/payments/{_checked_payment_id(payment_id)}")


def capture_payment(payment_id: str, amount_minor: int) -> dict:
    return _call("POST", f"/payments/{_checked_payment_id(payment_id)}/capture",
                 json={"amount": amount_minor, "currency": config.CURRENCY_CODE})
