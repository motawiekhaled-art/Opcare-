# AMQP consumer connector (`amqp`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.27 (draft.12). Reads messages from a client's AMQP broker:

- **AMQP 0-9-1**: RabbitMQ, LavinMQ, Amazon MQ for RabbitMQ. An exchange is read through the connector's own
  exclusive, auto-delete queue (a copy of the stream; other consumers are not affected), or an existing queue is consumed.
- **AMQP 1.0**: Azure Event Hubs and Service Bus (SASL PLAIN with a shared access key name and key, TLS 5671),
  RabbitMQ 4, ActiveMQ Artemis, Qpid. Receiving links on queues, subscriptions or Event Hubs partitions, with an
  optional selector filter.

Message bodies become tag values the same way as the MQTT connector (JSON pointers or plain values, spec 8a), selected
by source, routing key (topic syntax) and headers / application properties.

**Opcare's own AMQP code**, standard library only; no pika, Proton, kombu or azure-eventhub in the product or its image.

| File | Content |
|---|---|
| `amqp091.py` | 0-9-1 frames and field tables, handshake (PLAIN, AMQPLAIN, EXTERNAL), heartbeats, Qos, temporary queue + bindings, passive declare, Basic.Consume / Deliver / Ack |
| `amqp10.py` | 1.0 type system, frames, SASL, Open / Begin / Attach (receiver), credit, multi-frame transfers, dispositions, idle time-out, broker error conditions |
| `values.py` | JSON pointers, time stamps, typed values (a copy of the MQTT connector's; keep the two in step) |
| `connector.py` | Sources, point matching, reconnect, browse (non-destructive sources only), test_connection (checks queues without consuming) |

- **Read-only (spec 12 and 15.27):** it never publishes, declares exchanges or durable queues, purges or deletes.
  It acknowledges what it has received (rule 12.6): from an existing queue, that removes the message, as for any
  consumer — use an exchange source (0-9-1) or `browse: true` (1.0, where the broker offers it) to leave queues alone.
- **Event Hubs:** one source per partition (`hub/ConsumerGroups/group/Partitions/n`); use a consumer group of its
  own and the selector `amqp.annotation.x-opt-offset > '@latest'` to start at new events.

Tests: `python -m pytest connectors/amqp/tests -q` — codecs, both protocols end to end against
`tools/simulators/amqp_broker.py` (values, routing keys, headers, broker restart, TLS, wrong password, missing queue,
browse, read-only). Independent peers, test-only: pika (BSD) and Qpid Proton (Apache-2.0) against the simulator, Proton
as a 1.0 peer for the connector, and RabbitMQ 4 with both protocols in the CI job *iot-interop*.
