"""Container entry point: python -m amqp_connector"""
from opcare_connector_sdk import run

from .connector import AmqpConnector

if __name__ == "__main__":
    run(AmqpConnector())
