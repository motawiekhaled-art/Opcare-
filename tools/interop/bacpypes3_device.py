"""Independent BACnet/IP device for the BACnet interoperability test, built on bacpypes3 (MIT; test opponent only,
never part of the product). Run with a Python that has bacpypes3:

    python tools/interop/bacpypes3_device.py PORT

Prints READY, then reads commands from stdin:  set <object-type> <instance> <value>  |  quit
"""
import asyncio
import sys

from bacpypes3.app import Application
from bacpypes3.argparse import SimpleArgumentParser
from bacpypes3.local.analog import AnalogInputObject, AnalogValueObject
from bacpypes3.local.binary import BinaryInputObject, BinaryValueObject
from bacpypes3.local.multistate import MultiStateValueObject

PORT = sys.argv[1] if len(sys.argv) > 1 else "47809"


async def main() -> None:
    args = SimpleArgumentParser().parse_args(["--address", f"127.0.0.1/8:{PORT}", "--instance", "599",
                                              "--name", "bacpypes3 test device", "--vendoridentifier", "999"])
    app = Application.from_args(args)
    objs = {
        ("analog-input", 1): AnalogInputObject(objectIdentifier=("analog-input", 1), objectName="Zone temperature",
                                               presentValue=21.5, statusFlags=[0, 0, 0, 0], eventState="normal",
                                               outOfService=False, units="degreesCelsius", covIncrement=0.1,
                                               description="Office zone"),
        ("analog-value", 1): AnalogValueObject(objectIdentifier=("analog-value", 1), objectName="Setpoint",
                                               presentValue=22.0, statusFlags=[0, 0, 0, 0], eventState="normal",
                                               outOfService=False, units="degreesCelsius", covIncrement=0.1),
        ("binary-input", 1): BinaryInputObject(objectIdentifier=("binary-input", 1), objectName="Fan status",
                                               presentValue="active", statusFlags=[0, 0, 0, 0], eventState="normal",
                                               outOfService=False, polarity="normal"),
        ("binary-value", 1): BinaryValueObject(objectIdentifier=("binary-value", 1), objectName="Occupied",
                                               presentValue="inactive", statusFlags=[0, 0, 0, 0], eventState="normal",
                                               outOfService=False),
        ("multi-state-value", 1): MultiStateValueObject(objectIdentifier=("multi-state-value", 1), objectName="Mode",
                                                        presentValue=2, numberOfStates=3, statusFlags=[0, 0, 0, 0],
                                                        eventState="normal", outOfService=False,
                                                        stateText=["Off", "Day", "Night"]),
    }
    for o in objs.values():
        app.add_object(o)
    print("READY", flush=True)
    loop = asyncio.get_running_loop()
    while True:
        line = (await loop.run_in_executor(None, sys.stdin.readline)).strip()
        if not line or line == "quit":
            break
        cmd, typ, inst, value = line.split()
        if cmd == "set":
            o = objs[(typ, int(inst))]
            o.presentValue = float(value) if typ.startswith("analog") else int(value) if typ.startswith("multi") else value
            print("OK", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
