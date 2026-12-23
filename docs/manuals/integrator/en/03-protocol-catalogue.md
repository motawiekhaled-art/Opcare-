# Protocol catalogue

The table below is made from the product itself: one line for each connector type whose configuration schema ships
with this release. "Read only" connectors cannot write to devices. The four "control image" types also have a
separate image that can send granted commands (chapter 7).

{{connectors}}

## Choosing the interface

| Equipment | First choice | Also |
|---|---|---|
| PLCs | OPC UA (built-in server) | Modbus TCP, S7, EtherNet/IP, FINS, MELSEC |
| Substations, protection relays | IEC 61850 MMS | IEC 60870-5-104, DNP3, Modbus |
| Utilities' RTUs and SCADA | IEC 104 or DNP3 | OPC UA, Modbus |
| Building management | BACnet/IP | Modbus, KNX, LonWorks, OPC UA |
| Meters | M-Bus, wireless M-Bus, DLMS/COSEM | Modbus, the meter vendor's head-end (REST, SQL) |
| EV chargers | OCPP (as a read-only proxy) | Modbus |
| IoT sensors | MQTT, LoRaWAN, Zigbee, BLE gateways | REST, CoAP, LwM2M |
| IT and network equipment | SNMP, Redfish, IPMI, NETCONF, Prometheus | REST |
| Business systems | SQL, REST | files, AMQP |

Each connector's settings and the requests it may send are in its profile in section 15 of the specification.
