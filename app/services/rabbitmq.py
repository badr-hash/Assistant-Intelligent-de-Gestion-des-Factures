from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import aio_pika

from app.core.config import Settings

logger = logging.getLogger(__name__)

EVENTS_EXCHANGE = "invoiceflow.events"
DEAD_LETTER_EXCHANGE = "invoiceflow.dead"
EXTRACTION_QUEUE = "invoice.extraction"
EXTRACTION_RESULTS_QUEUE = "invoice.extraction.results"
MAX_MESSAGE_RETRIES = 3


class MessageBrokerError(RuntimeError):
    pass


class RabbitMQExtractionPublisher:
    def __init__(self, settings: Settings):
        self.settings = settings

    async def publish_invoice(
        self,
        invoice_id: int,
        job_id: str,
        object_name: str,
        file_name: str,
        content_type: str,
    ) -> None:
        if not self.settings.rabbitmq_url or not self.settings.internal_service_token:
            raise MessageBrokerError("RabbitMQ and the internal service token must be configured.")
        await publish_event(
            self.settings.rabbitmq_url,
            EXTRACTION_QUEUE,
            {
                "invoice_id": invoice_id,
                "job_id": job_id,
                "object_name": object_name,
                "file_name": file_name,
                "content_type": content_type,
                "service_token": self.settings.internal_service_token,
            },
            job_id,
        )


async def publish_event(
    broker_url: str,
    routing_key: str,
    payload: dict[str, Any],
    message_id: str,
) -> None:
    last_error: Exception | None = None
    for attempt in range(MAX_MESSAGE_RETRIES):
        connection: aio_pika.abc.AbstractRobustConnection | None = None
        try:
            connection = await aio_pika.connect_robust(broker_url, timeout=5)
            channel = await connection.channel(publisher_confirms=True)
            exchange = await channel.declare_exchange(
                EVENTS_EXCHANGE,
                aio_pika.ExchangeType.DIRECT,
                durable=True,
            )
            message = aio_pika.Message(
                body=json.dumps(payload).encode("utf-8"),
                content_type="application/json",
                delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                message_id=message_id,
            )
            await exchange.publish(message, routing_key=routing_key, mandatory=True)
            return
        except (aio_pika.exceptions.AMQPException, OSError, TimeoutError) as exc:
            last_error = exc
            if attempt + 1 < MAX_MESSAGE_RETRIES:
                await asyncio.sleep(0.25 * (attempt + 1))
        finally:
            if connection is not None and not connection.is_closed:
                await connection.close()

    raise MessageBrokerError(f"Could not publish event to {routing_key}.") from last_error


async def declare_consumer_queue(channel: aio_pika.abc.AbstractChannel, queue_name: str) -> aio_pika.abc.AbstractQueue:
    events_exchange = await channel.declare_exchange(
        EVENTS_EXCHANGE,
        aio_pika.ExchangeType.DIRECT,
        durable=True,
    )
    dead_exchange = await channel.declare_exchange(
        DEAD_LETTER_EXCHANGE,
        aio_pika.ExchangeType.DIRECT,
        durable=True,
    )
    dead_queue_name = f"{queue_name}.dead"
    dead_queue = await channel.declare_queue(dead_queue_name, durable=True)
    await dead_queue.bind(dead_exchange, routing_key=dead_queue_name)

    retry_queue = await channel.declare_queue(
        f"{queue_name}.retry",
        durable=True,
        arguments={
            "x-message-ttl": 5000,
            "x-dead-letter-exchange": EVENTS_EXCHANGE,
            "x-dead-letter-routing-key": queue_name,
        },
    )
    del retry_queue
    queue = await channel.declare_queue(
        queue_name,
        durable=True,
        arguments={
            "x-dead-letter-exchange": DEAD_LETTER_EXCHANGE,
            "x-dead-letter-routing-key": dead_queue_name,
        },
    )
    await queue.bind(events_exchange, routing_key=queue_name)
    return queue


async def retry_or_dead_letter(message: aio_pika.abc.AbstractIncomingMessage, queue_name: str) -> bool:
    retry_count = int((message.headers or {}).get("x-retry-count", 0))
    if retry_count >= MAX_MESSAGE_RETRIES:
        await message.reject(requeue=False)
        return False

    headers = dict(message.headers or {})
    headers["x-retry-count"] = retry_count + 1
    retry_message = aio_pika.Message(
        body=message.body,
        headers=headers,
        content_type=message.content_type,
        delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
        message_id=message.message_id,
    )
    await message.channel.default_exchange.publish(
        retry_message,
        routing_key=f"{queue_name}.retry",
        mandatory=True,
    )
    await message.ack()
    return True


def verify_service_token(payload: dict[str, Any], expected_token: str | None) -> bool:
    import secrets

    provided_token = payload.get("service_token")
    if not expected_token or not isinstance(provided_token, str):
        return False
    return secrets.compare_digest(provided_token.encode("utf-8"), expected_token.encode("utf-8"))
