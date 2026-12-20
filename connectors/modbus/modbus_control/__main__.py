"""Control image entry point: python -m modbus_control"""
from opcare_control import run_control

from .connector import ModbusControlConnector

if __name__ == "__main__":
    run_control(ModbusControlConnector())
