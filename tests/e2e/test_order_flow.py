"""
End-to-end test of the whole platform: register, browse, add to cart, order, pay, notify.

Targets a running stack. By default it talks to each service on localhost
(docker compose). Set GATEWAY_URL to go through the Kubernetes Gateway instead:

    GATEWAY_URL=http://localhost:8080 pytest tests/e2e

For a deterministic run, start the payment service with PAYMENT_SUCCESS_RATE=1.0.
"""
import os
import time
import uuid

import httpx
import pytest

PORTS = {"auth": 8001, "catalog": 8002, "cart": 8003, "order": 8004,
         "payment": 8005, "notification": 8006}


def service_url(name: str) -> str:
    gateway = os.getenv("GATEWAY_URL")
    if gateway:
        return f"{gateway.rstrip('/')}/{name}"
    return f"http://localhost:{PORTS[name]}"


def wait_until_healthy(timeout: int = 120) -> None:
    deadline = time.time() + timeout
    pending = set(PORTS)
    while pending and time.time() < deadline:
        for name in sorted(pending):
            try:
                if httpx.get(f"{service_url(name)}/health", timeout=3).status_code == 200:
                    pending.discard(name)
            except httpx.HTTPError:
                pass
        if pending:
            time.sleep(2)
    assert not pending, f"services not healthy in time: {sorted(pending)}"


@pytest.fixture(scope="module")
def http():
    wait_until_healthy()
    with httpx.Client(timeout=15) as client:
        yield client


@pytest.fixture(scope="module")
def user():
    return f"user-{uuid.uuid4().hex[:8]}"


def test_readiness_and_metrics(http):
    for name in PORTS:
        assert http.get(f"{service_url(name)}/ready").status_code == 200, name
    metrics = http.get(f"{service_url('catalog')}/metrics")
    assert metrics.status_code == 200
    assert "http_request" in metrics.text


def test_auth_register_login_verify(http):
    email = f"{uuid.uuid4().hex[:8]}@example.com"
    creds = {"name": "Test User", "email": email, "password": "correct-horse-battery"}

    assert http.post(f"{service_url('auth')}/register", json=creds).status_code == 201
    assert http.post(f"{service_url('auth')}/register", json=creds).status_code == 409

    bad = http.post(f"{service_url('auth')}/login", json={**creds, "password": "wrong-password"})
    assert bad.status_code == 401

    login = http.post(f"{service_url('auth')}/login", json={k: creds[k] for k in ("email", "password")})
    assert login.status_code == 200
    token = login.json()["access_token"]

    who = http.get(f"{service_url('auth')}/verify", headers={"Authorization": f"Bearer {token}"})
    assert who.status_code == 200
    assert who.json()["email"] == email

    assert http.get(f"{service_url('auth')}/verify",
                    headers={"Authorization": "Bearer not-a-token"}).status_code == 401


def test_full_purchase_flow(http, user):
    # catalog: create a product and read it back
    created = http.post(
        f"{service_url('catalog')}/products",
        json={"name": "E2E Widget", "description": "test", "price": "19.99", "stock_quantity": 10},
    )
    assert created.status_code == 201
    product = created.json()
    pid = product["id"]
    assert any(p["id"] == pid for p in http.get(f"{service_url('catalog')}/products").json())

    # cart: add twice, totals computed from live catalog prices
    cart_url = f"{service_url('cart')}/cart/{user}"
    assert http.post(f"{cart_url}/add", json={"product_id": pid, "quantity": 1}).status_code == 200
    cart = http.post(f"{cart_url}/add", json={"product_id": pid, "quantity": 1}).json()
    assert cart["items"][0]["quantity"] == 2
    assert cart["grand_total"] == pytest.approx(39.98)

    assert http.post(f"{cart_url}/add", json={"product_id": 999999, "quantity": 1}).status_code == 404

    # order: place it (retry in case the payment simulator declines)
    order = None
    for _ in range(15):
        resp = http.post(f"{service_url('order')}/orders",
                         json={"user_id": user, "payment_method": "tok_visa"})
        if resp.status_code == 201:
            order = resp.json()
            break
        assert resp.status_code == 402, resp.text
    assert order is not None, "payment kept being declined"

    assert order["status"] == "paid"
    assert order["grand_total"] == pytest.approx(39.98)
    assert order["payment_ref"].startswith("pay_")

    # side effects: cart cleared, stock reduced, history and payment records exist
    assert http.get(cart_url).json()["items"] == []
    assert http.get(f"{service_url('catalog')}/products/{pid}").json()["stock_quantity"] == 8

    history = http.get(f"{service_url('order')}/orders/{user}").json()
    assert [o["order_id"] for o in history] == [order["order_id"]]
    status_resp = http.get(f"{service_url('order')}/orders/{order['order_id']}/status").json()
    assert status_resp["status"] == "paid"

    tx = http.get(f"{service_url('payment')}/transactions/{order['order_id']}").json()
    assert tx["status"] == "success"
    assert tx["payment_ref"] == order["payment_ref"]


def test_empty_cart_cannot_be_ordered(http):
    resp = http.post(f"{service_url('order')}/orders",
                     json={"user_id": f"empty-{uuid.uuid4().hex[:6]}", "payment_method": "tok_visa"})
    assert resp.status_code == 400


def test_input_validation(http):
    assert http.post(f"{service_url('catalog')}/products", json={"name": "", "price": "1"}).status_code == 422
    assert http.post(f"{service_url('cart')}/cart/someone/add",
                     json={"product_id": 1, "quantity": 0}).status_code == 422
