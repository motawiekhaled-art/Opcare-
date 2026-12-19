"""Control image entry point: python -m opcua_control"""
from opcare_control import run_control

from .connector import OpcUaControlConnector

if __name__ == "__main__":
    run_control(OpcUaControlConnector())
