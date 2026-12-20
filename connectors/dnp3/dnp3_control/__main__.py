"""Control image entry point: python -m dnp3_control"""
from opcare_control import run_control

from .connector import Dnp3ControlConnector

if __name__ == "__main__":
    run_control(Dnp3ControlConnector())
