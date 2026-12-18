"""Checkout, payment verification and the gateway webhook."""
import json
import logging

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import PlainTextResponse

from .. import config, db, payments, razorpay, security
from ..web import flash, redirect, render

router = APIRouter()
student = Depends(security.require_student)
log = logging.getLogger("olympiad.payments")


def _own_payment_or_404(payment_id: int, user):
    pay = db.one(
        "SELECT p.*, r.user_id, r.exam_id, e.title FROM payments p JOIN registrations r ON r.id = p.registration_id "
        "JOIN exams e ON e.id = r.exam_id WHERE p.id = ?", (payment_id,))
    if not pay or pay["user_id"] != user["id"]:
        raise HTTPException(404, "Payment not found.")
    return pay


def _checkout_options(pay, order_id: str, user) -> dict:
    """Public values for Razorpay's hosted checkout. The key SECRET is never put in a page."""
    return {"key": config.RAZORPAY_KEY_ID, "order_id": order_id, "amount": payments.amount_minor(pay),
            "currency": config.CURRENCY_CODE, "name": "Maths Olympiad", "description": pay["title"],
            "prefill": {"name": user["name"], "email": user["email"]}, "theme": {"color": "#4338ca"}}


@router.get("/pay/{payment_id}")
def checkout(request: Request, payment_id: int, user=student):
    pay = _own_payment_or_404(payment_id, user)
    if pay["status"] != "created":
        return redirect("/dashboard")
    if pay["provider"] != payments.provider():  # created under another provider: restart from the exam page
        return redirect(f"/exams/{pay['exam_id']}")
    if payments.provider() == "test":
        return render(request, "checkout.html", pay=pay, provider="test")
    try:
        order_id = payments.ensure_order(pay)
    except razorpay.GatewayError as exc:
        flash(request, str(exc), "error")
        return redirect("/dashboard")
    response = render(request, "checkout.html", pay=pay, provider="razorpay", rzp=_checkout_options(pay, order_id, user),
                      rzp_test=razorpay.is_test_mode())
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/pay/{payment_id}/verify")
def verify(request: Request, payment_id: int, razorpay_order_id: str = Form(""), razorpay_payment_id: str = Form(""),
           razorpay_signature: str = Form(""), user=student):
    """Called by our own checkout page after Razorpay reports success. The browser is NOT trusted:
    we re-check the signature and ask Razorpay directly before marking anything paid."""
    pay = _own_payment_or_404(payment_id, user)
    try:
        paid = payments.verify_checkout(pay, razorpay_order_id, razorpay_payment_id, razorpay_signature)
    except razorpay.GatewayError:
        flash(request, "We could not confirm your payment with the bank yet. If money was deducted, your registration "
                       "will be confirmed automatically within a few minutes. Check your dashboard shortly.", "info")
        return redirect("/dashboard")
    if paid:
        flash(request, "Payment received. You are registered!", "success")
    else:
        flash(request, "We could not verify that payment. If money was deducted, contact support with your payment "
                       "reference; it will be reconciled.", "error")
    return redirect("/dashboard")


@router.post("/pay/{payment_id}/complete")
def complete_test_payment(request: Request, payment_id: int, outcome: str = Form("success"), user=student):
    """TEST gateway only. With a live provider this endpoint must not exist, or anyone could pay for free."""
    if payments.provider() != "test":
        raise HTTPException(404, "Not found.")
    pay = _own_payment_or_404(payment_id, user)
    success = outcome == "success"
    if payments.settle(pay["id"], success):
        flash(request, "Payment received. You are registered!" if success else "Payment failed. You can try again from your dashboard.",
              "success" if success else "error")
    return redirect("/dashboard")


@router.post("/webhooks/razorpay")
async def razorpay_webhook(request: Request):
    """Server-to-server. No session, no CSRF token: authenticated solely by the HMAC signature over the raw body."""
    raw = await request.body()
    if len(raw) > 100_000 or not razorpay.valid_webhook_signature(raw, request.headers.get("x-razorpay-signature", "")):
        log.warning("Rejected webhook with bad signature")
        return PlainTextResponse("invalid signature", status_code=400)
    try:
        event = json.loads(raw)
    except ValueError:
        return PlainTextResponse("bad payload", status_code=400)
    settled = payments.handle_razorpay_event(event)
    log.info("Webhook %s processed (settled=%s)", event.get("event"), settled)
    return PlainTextResponse("ok")  # always 200 once authentic, so Razorpay does not retry harmless events
