"""Control image entry point: python -m iec104_control"""
from opcare_control import run_control

from .connector import Iec104ControlConnector

if __name__ == "__main__":
    run_control(Iec104ControlConnector())
