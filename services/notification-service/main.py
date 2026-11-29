import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager

import aio_pika
import uvicorn
from fastapi import FastAPI, HTTPException, status
from prometheus_fastapi_instrumentator import Instrumentator

# ── Logging ───────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)
log = logging.getLogger("notifications")

# ── Config ────────────────────────────────────────────────────────────────────

RABBITMQ_URL = os.environ["RABBITMQ_URL"]
PORT = int(os.getenv("PORT", "8006"))
EXCHANGE_NAME = "orders"
QUEUE_NAME = "order_notifications"
ROUTING_KEY = "order.placed"

# ── Message handler ───────────────────────────────────────────────────────────


async def handle_order_placed(message: aio_pika.abc.AbstractIncomingMessage) -> None:
    """
    Process an OrderPlaced event from RabbitMQ.
    Acks on success, rejects without requeue on unrecoverable parse errors
    so poison messages don't loop forever.
    """
    async with message.process(requeue=False):
        try:
            payload = json.loads(message.body.decode())
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            log.error("Failed to decode message body: %s: dropping message", exc)
            return

        order_id = payload.get("order_id", "<unknown>")
        user_id = payload.get("user_id", "<unknown>")
        grand_total = float(payload.get("grand_total") or 0.0)
        order_status = payload.get("status", "")

        # Simulated email / notification send
        log.info(
            "Order %s confirmed for user %s. Total: $%.2f",
            order_id,
            user_id,
            grand_total,
        )
        log.info(
            "    status=%s  items=%d  payment_ref=%s",
            order_status,
            len(payload.get("items", [])),
            payload.get("payment_ref", "n/a"),
        )


# ── RabbitMQ consumer (runs as a background asyncio task) ─────────────────────


async def consume_forever() -> None:
    """
    Connect to RabbitMQ with automatic reconnection, declare the shared
    exchange + queue, and consume messages indefinitely.
    """
    while True:
        try:
            log.info("Connecting to RabbitMQ ...")
            connection = await aio_pika.connect_robust(RABBITMQ_URL, reconnect_interval=5)

            async with connection:
                channel = await connection.channel()
                await channel.set_qos(prefetch_count=10)

                # Declare exchange (must match the Order service declaration)
                exchange = await channel.declare_exchange(
                    EXCHANGE_NAME, aio_pika.ExchangeType.TOPIC, durable=True
                )

                # Durable queue survives broker restarts
                queue = await channel.declare_queue(QUEUE_NAME, durable=True)
                await queue.bind(exchange, routing_key=ROUTING_KEY)

                log.info(
                    "Listening on queue '%s' (exchange='%s', key='%s') ...",
                    QUEUE_NAME,
                    EXCHANGE_NAME,
                    ROUTING_KEY,
                )

                await queue.consume(handle_order_placed)

                # Block here until the connection drops
                await asyncio.Future()

        except asyncio.CancelledError:
            log.info("Consumer task cancelled: shutting down.")
            break
        except Exception as exc:
            log.error("RabbitMQ connection lost: %s: retrying in 5 s ...", exc)
            await asyncio.sleep(5)


# ── Lifecycle ─────────────────────────────────────────────────────────────────


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.consumer_task = asyncio.create_task(consume_forever(), name="rabbitmq-consumer")
    log.info("Notification service started.")
    yield
    app.state.consumer_task.cancel()
    try:
        await app.state.consumer_task
    except asyncio.CancelledError:
        pass
    log.info("Notification service stopped.")


app = FastAPI(title="Order Notification Service", version="1.1.0", lifespan=lifespan)
Instrumentator(excluded_handlers=["/health", "/ready", "/metrics"]).instrument(app).expose(
    app, include_in_schema=False
)

# ── Routes ────────────────────────────────────────────────────────────────────


@app.get("/health")
async def health():
    """Liveness probe: the process is up and reports the consumer state."""
    consumer_alive = not app.state.consumer_task.done()
    return {"status": "ok", "consumer": "running" if consumer_alive else "stopped"}


@app.get("/ready", include_in_schema=False)
async def ready():
    """Readiness probe: the background RabbitMQ consumer task is alive."""
    if app.state.consumer_task.done():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "consumer stopped")
    return {"status": "ready"}


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=PORT, reload=False)
