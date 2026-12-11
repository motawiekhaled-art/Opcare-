"""Simulated GigE Vision camera for tests and the demo: GVCP (discovery, READREG, READMEM, WRITEREG, PACKETRESEND,
heartbeat and control privilege) and GVSP image streaming, with a GenICam description (zipped XML) of its own.

A vision application (or the test, or Aravis) takes control, sets the stream destination and starts acquisition; the
Opcare connector only watches: it reads registers with monitor access and listens to the multicast stream. The camera
records every write and from where, so a test can prove the connector never wrote anything.

Run on its own:  python tools/simulators/gige_camera.py --host 127.0.0.2 [--port 3956] [--stream 239.192.1.10:50010]
"""
from __future__ import annotations

import argparse
import asyncio
import io
import math
import random
import socket
import struct
import time
import zipfile


def no_connreset(s: socket.socket) -> None:
    """Windows only: WSAIoctl(SIO_UDP_CONNRESET, FALSE) — Python's socket.ioctl does not offer that control."""
    import sys
    if sys.platform != "win32":
        return
    try:
        import ctypes
        flag, returned = ctypes.c_uint32(0), ctypes.c_uint32(0)
        ctypes.windll.ws2_32.WSAIoctl(ctypes.c_size_t(s.fileno()), ctypes.c_uint32(0x9800000C), ctypes.byref(flag), 4, None, 0,
                                      ctypes.byref(returned), None, None)
    except Exception:                                              # noqa: BLE001 - best effort
        pass


def udp_socket(host: str, port: int, family: int = socket.AF_INET) -> socket.socket:
    """A bound UDP socket. On Windows an ICMP 'port unreachable' would otherwise make the socket's next receive fail
    (WSAECONNRESET) and stop asyncio's reading: that report is switched off (SIO_UDP_CONNRESET)."""
    s = socket.socket(family, socket.SOCK_DGRAM)
    no_connreset(s)
    s.bind((host, port))
    s.setblocking(False)
    return s

GVCP_PORT = 3956
MONO8, BAYER_RG8, RGB8 = 0x01080001, 0x01080009, 0x02180014

# feature registers of this camera (manufacturer-specific space)
R_WIDTH, R_HEIGHT, R_OFFX, R_OFFY, R_PIXFMT = 0x10000, 0x10004, 0x10008, 0x1000C, 0x10010
R_ACQ_MODE, R_ACQ_START, R_ACQ_STOP, R_ACQ_STATUS = 0x10020, 0x10024, 0x10028, 0x1002C
R_FRAME_RATE, R_EXPOSURE_US, R_GAIN_CENTI, R_TEMP = 0x10030, 0x10034, 0x10038, 0x1003C
R_TRIGGER_MODE, R_LINE_STATUS, R_FRAMES, R_STATUS_FLAGS, R_SENSOR_W, R_SENSOR_H = 0x10040, 0x10044, 0x10048, 0x1004C, 0x10050, 0x10054
XML_ADDR = 0x100000

XML = """<?xml version="1.0" encoding="utf-8"?>
<RegisterDescription ModelName="{model}" VendorName="{vendor}" StandardNameSpace="GEV" SchemaMajorVersion="1" SchemaMinorVersion="1"
  SchemaSubMinorVersion="0" MajorVersion="1" MinorVersion="2" SubMinorVersion="0" ToolTip="Opcare simulated camera" ProductGuid="0" VersionGuid="0"
  xmlns="http://www.genicam.org/GenApi/Version_1_1" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <Category Name="Root" NameSpace="Standard">
    <pFeature>DeviceControl</pFeature><pFeature>ImageFormatControl</pFeature><pFeature>AcquisitionControl</pFeature>
    <pFeature>AnalogControl</pFeature><pFeature>DigitalIOControl</pFeature><pFeature>TransportLayerControl</pFeature>
  </Category>
  <Category Name="DeviceControl" NameSpace="Standard">
    <pFeature>DeviceVendorName</pFeature><pFeature>DeviceModelName</pFeature><pFeature>DeviceVersion</pFeature><pFeature>DeviceID</pFeature>
    <pFeature>DeviceUserID</pFeature><pFeature>DeviceTemperature</pFeature><pFeature>DeviceStatusOverTemperature</pFeature>
    <pFeature>DeviceStatusSensorError</pFeature>
  </Category>
  <StringReg Name="DeviceVendorName" NameSpace="Standard"><DisplayName>Vendor Name</DisplayName><Address>0x48</Address><Length>32</Length><AccessMode>RO</AccessMode><pPort>Device</pPort></StringReg>
  <StringReg Name="DeviceModelName" NameSpace="Standard"><Address>0x68</Address><Length>32</Length><AccessMode>RO</AccessMode><pPort>Device</pPort></StringReg>
  <StringReg Name="DeviceVersion" NameSpace="Standard"><Address>0x88</Address><Length>32</Length><AccessMode>RO</AccessMode><pPort>Device</pPort></StringReg>
  <StringReg Name="DeviceID" NameSpace="Standard"><DisplayName>Serial number</DisplayName><Address>0xD8</Address><Length>16</Length><AccessMode>RO</AccessMode><pPort>Device</pPort></StringReg>
  <StringReg Name="DeviceUserID" NameSpace="Standard"><Address>0xE8</Address><Length>16</Length><AccessMode>RW</AccessMode><pPort>Device</pPort></StringReg>
  <Float Name="DeviceTemperature" NameSpace="Standard"><DisplayName>Device temperature</DisplayName><pValue>DeviceTemperatureConverter</pValue><Unit>C</Unit></Float>
  <Converter Name="DeviceTemperatureConverter"><FormulaTo>FROM * 10</FormulaTo><FormulaFrom>TO / 10</FormulaFrom><pValue>DeviceTemperatureRaw</pValue></Converter>
  <IntReg Name="DeviceTemperatureRaw"><Address>{R_TEMP}</Address><Length>4</Length><AccessMode>RO</AccessMode><pPort>Device</pPort><Sign>Signed</Sign><Endianess>BigEndian</Endianess></IntReg>
  <StructReg Comment="StatusFlags"><Address>{R_STATUS_FLAGS}</Address><Length>4</Length><AccessMode>RO</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess>
    <StructEntry Name="DeviceStatusOverTemperature"><Bit>31</Bit></StructEntry>
    <StructEntry Name="DeviceStatusSensorError"><Bit>30</Bit></StructEntry>
  </StructReg>
  <Category Name="ImageFormatControl" NameSpace="Standard">
    <pFeature>SensorWidth</pFeature><pFeature>SensorHeight</pFeature><pFeature>Width</pFeature><pFeature>Height</pFeature>
    <pFeature>OffsetX</pFeature><pFeature>OffsetY</pFeature><pFeature>PixelFormat</pFeature><pFeature>PayloadSize</pFeature>
  </Category>
  <Integer Name="SensorWidth" NameSpace="Standard"><pValue>SensorWidthReg</pValue></Integer>
  <IntReg Name="SensorWidthReg"><Address>{R_SENSOR_W}</Address><Length>4</Length><AccessMode>RO</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></IntReg>
  <Integer Name="SensorHeight" NameSpace="Standard"><pValue>SensorHeightReg</pValue></Integer>
  <IntReg Name="SensorHeightReg"><Address>{R_SENSOR_H}</Address><Length>4</Length><AccessMode>RO</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></IntReg>
  <Integer Name="Width" NameSpace="Standard"><pValue>WidthReg</pValue><Min>16</Min><pMax>SensorWidth</pMax><Inc>4</Inc></Integer>
  <IntReg Name="WidthReg"><Address>{R_WIDTH}</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></IntReg>
  <Integer Name="Height" NameSpace="Standard"><pValue>HeightReg</pValue><Min>16</Min><pMax>SensorHeight</pMax><Inc>2</Inc></Integer>
  <IntReg Name="HeightReg"><Address>{R_HEIGHT}</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></IntReg>
  <Integer Name="OffsetX" NameSpace="Standard"><pValue>OffsetXReg</pValue><Min>0</Min><Max>4096</Max></Integer>
  <IntReg Name="OffsetXReg"><Address>{R_OFFX}</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></IntReg>
  <Integer Name="OffsetY" NameSpace="Standard"><pValue>OffsetYReg</pValue><Min>0</Min><Max>4096</Max></Integer>
  <IntReg Name="OffsetYReg"><Address>{R_OFFY}</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></IntReg>
  <Enumeration Name="PixelFormat" NameSpace="Standard"><DisplayName>Pixel format</DisplayName>
    <EnumEntry Name="Mono8"><Value>{MONO8}</Value></EnumEntry>
    <EnumEntry Name="BayerRG8"><Value>{BAYER_RG8}</Value></EnumEntry>
    <EnumEntry Name="RGB8"><DisplayName>RGB 8-bit</DisplayName><Value>{RGB8}</Value></EnumEntry>
    <pValue>PixelFormatReg</pValue></Enumeration>
  <IntReg Name="PixelFormatReg"><Address>{R_PIXFMT}</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></IntReg>
  <IntSwissKnife Name="PayloadSize" NameSpace="Standard"><pVariable Name="W">Width</pVariable><pVariable Name="H">Height</pVariable>
    <pVariable Name="PF">PixelFormat</pVariable><Formula>W * H * ((PF &gt;&gt; 16) &amp; 0xFF) / 8</Formula></IntSwissKnife>
  <Category Name="AcquisitionControl" NameSpace="Standard">
    <pFeature>AcquisitionMode</pFeature><pFeature>AcquisitionStart</pFeature><pFeature>AcquisitionStop</pFeature>
    <pFeature>AcquisitionStatus</pFeature><pFeature>AcquisitionFrameRate</pFeature><pFeature>ExposureTime</pFeature>
    <pFeature>TriggerMode</pFeature><pFeature>FrameCounter</pFeature>
  </Category>
  <Enumeration Name="AcquisitionMode" NameSpace="Standard"><EnumEntry Name="Continuous"><Value>1</Value></EnumEntry>
    <EnumEntry Name="SingleFrame"><Value>2</Value></EnumEntry><pValue>AcquisitionModeReg</pValue></Enumeration>
  <IntReg Name="AcquisitionModeReg"><Address>{R_ACQ_MODE}</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></IntReg>
  <Command Name="AcquisitionStart" NameSpace="Standard"><pValue>AcquisitionStartReg</pValue><CommandValue>1</CommandValue></Command>
  <IntReg Name="AcquisitionStartReg"><Address>{R_ACQ_START}</Address><Length>4</Length><AccessMode>WO</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></IntReg>
  <Command Name="AcquisitionStop" NameSpace="Standard"><pValue>AcquisitionStopReg</pValue><CommandValue>1</CommandValue></Command>
  <IntReg Name="AcquisitionStopReg"><Address>{R_ACQ_STOP}</Address><Length>4</Length><AccessMode>WO</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></IntReg>
  <Boolean Name="AcquisitionStatus" NameSpace="Standard"><pValue>AcquisitionStatusReg</pValue><OnValue>1</OnValue><OffValue>0</OffValue></Boolean>
  <IntReg Name="AcquisitionStatusReg"><Address>{R_ACQ_STATUS}</Address><Length>4</Length><AccessMode>RO</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></IntReg>
  <Float Name="AcquisitionFrameRate" NameSpace="Standard"><pValue>AcquisitionFrameRateReg</pValue><Min>1</Min><Max>120</Max><Unit>Hz</Unit></Float>
  <FloatReg Name="AcquisitionFrameRateReg"><Address>{R_FRAME_RATE}</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></FloatReg>
  <Float Name="ExposureTime" NameSpace="Standard"><pValue>ExposureTimeConverter</pValue><Unit>us</Unit></Float>
  <Converter Name="ExposureTimeConverter"><FormulaTo>FROM</FormulaTo><FormulaFrom>TO * 1.0</FormulaFrom><pValue>ExposureTimeReg</pValue></Converter>
  <IntReg Name="ExposureTimeReg"><Address>{R_EXPOSURE_US}</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></IntReg>
  <Enumeration Name="TriggerMode" NameSpace="Standard"><EnumEntry Name="Off"><Value>0</Value></EnumEntry><EnumEntry Name="On"><Value>1</Value></EnumEntry>
    <pValue>TriggerModeReg</pValue></Enumeration>
  <IntReg Name="TriggerModeReg"><Address>{R_TRIGGER_MODE}</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></IntReg>
  <Integer Name="FrameCounter" NameSpace="Custom"><pValue>FrameCounterReg</pValue></Integer>
  <IntReg Name="FrameCounterReg"><Address>{R_FRAMES}</Address><Length>4</Length><AccessMode>RO</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></IntReg>
  <Category Name="AnalogControl" NameSpace="Standard"><pFeature>Gain</pFeature></Category>
  <Float Name="Gain" NameSpace="Standard"><pValue>GainConverter</pValue><Unit>dB</Unit></Float>
  <IntConverter Name="GainRawConverter"><FormulaTo>FROM</FormulaTo><FormulaFrom>TO</FormulaFrom><pValue>GainReg</pValue></IntConverter>
  <Converter Name="GainConverter"><pVariable Name="SCALE">GainScale</pVariable><FormulaTo>FROM * SCALE</FormulaTo><FormulaFrom>TO / SCALE</FormulaFrom><pValue>GainRawConverter</pValue></Converter>
  <Integer Name="GainScale"><Value>100</Value></Integer>
  <IntReg Name="GainReg"><Address>{R_GAIN_CENTI}</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></IntReg>
  <Category Name="DigitalIOControl" NameSpace="Standard"><pFeature>LineStatus0</pFeature><pFeature>LineStatus1</pFeature></Category>
  <Boolean Name="LineStatus0" NameSpace="Custom"><pValue>Line0Bit</pValue></Boolean>
  <MaskedIntReg Name="Line0Bit"><Address>{R_LINE_STATUS}</Address><Length>4</Length><AccessMode>RO</AccessMode><pPort>Device</pPort><Bit>31</Bit><Endianess>BigEndian</Endianess></MaskedIntReg>
  <Boolean Name="LineStatus1" NameSpace="Custom"><pValue>Line1Bit</pValue></Boolean>
  <MaskedIntReg Name="Line1Bit"><Address>{R_LINE_STATUS}</Address><Length>4</Length><AccessMode>RO</AccessMode><pPort>Device</pPort><Bit>30</Bit><Endianess>BigEndian</Endianess></MaskedIntReg>
  <Category Name="TransportLayerControl" NameSpace="Standard">
    <pFeature>GevSCPSPacketSize</pFeature><pFeature>GevSCPD</pFeature><pFeature>GevSCDA</pFeature><pFeature>GevSCPHostPort</pFeature>
    <pFeature>GevHeartbeatTimeout</pFeature><pFeature>GevTimestampTickFrequency</pFeature><pFeature>GevCCP</pFeature>
  </Category>
  <Integer Name="GevSCPSPacketSize" NameSpace="Standard"><pValue>GevSCPSPacketSizeReg</pValue><Min>576</Min><Max>9000</Max></Integer>
  <MaskedIntReg Name="GevSCPSPacketSizeReg"><Address>0xD04</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><LSB>31</LSB><MSB>16</MSB><Endianess>BigEndian</Endianess></MaskedIntReg>
  <Integer Name="GevSCPD" NameSpace="Standard"><pValue>GevSCPDReg</pValue></Integer>
  <IntReg Name="GevSCPDReg"><Address>0xD08</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></IntReg>
  <Integer Name="GevSCDA" NameSpace="Standard"><pValue>GevSCDAReg</pValue></Integer>
  <IntReg Name="GevSCDAReg"><Address>0xD18</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></IntReg>
  <Integer Name="GevSCPHostPort" NameSpace="Standard"><pValue>GevSCPHostPortReg</pValue></Integer>
  <MaskedIntReg Name="GevSCPHostPortReg"><Address>0xD00</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><LSB>31</LSB><MSB>16</MSB><Endianess>BigEndian</Endianess></MaskedIntReg>
  <Integer Name="GevHeartbeatTimeout" NameSpace="Standard"><pValue>GevHeartbeatTimeoutReg</pValue></Integer>
  <IntReg Name="GevHeartbeatTimeoutReg"><Address>0x938</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></IntReg>
  <IntSwissKnife Name="GevTimestampTickFrequency" NameSpace="Standard"><pVariable Name="HI">TickHigh</pVariable><pVariable Name="LO">TickLow</pVariable><Formula>(HI &lt;&lt; 32) | LO</Formula></IntSwissKnife>
  <IntReg Name="TickHigh"><Address>0x93C</Address><Length>4</Length><AccessMode>RO</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></IntReg>
  <IntReg Name="TickLow"><Address>0x940</Address><Length>4</Length><AccessMode>RO</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></IntReg>
  <Enumeration Name="GevCCP" NameSpace="Standard"><EnumEntry Name="OpenAccess"><Value>0</Value></EnumEntry>
    <EnumEntry Name="ExclusiveAccess"><Value>1</Value></EnumEntry><EnumEntry Name="ControlAccess"><Value>2</Value></EnumEntry>
    <pValue>GevCCPReg</pValue></Enumeration>
  <IntReg Name="GevCCPReg"><Address>0xA00</Address><Length>4</Length><AccessMode>RW</AccessMode><pPort>Device</pPort><Endianess>BigEndian</Endianess></IntReg>
  <Port Name="Device" NameSpace="Standard"/>
</RegisterDescription>
"""


class GigeCamera(asyncio.DatagramProtocol):
    def __init__(self, host: str = "127.0.0.1", port: int = 0, *, vendor: str = "Opcare Vision", model: str = "OV-GE1300",
                 serial: str = "OV21A0042", user_name: str = "line-3-inspect", width: int = 320, height: int = 240, fps: float = 20.0,
                 pixel_format: int = MONO8, packet_size: int = 1400, loss: float = 0.0, multi_readreg: bool = True, zipped: bool = True,
                 mac: bytes = b"\x00\x0c\xdf\x04\x21\x2a"):
        self.host, self.port = host, port
        self.vendor, self.model, self.serial, self.user_name = vendor, model, serial, user_name
        self.loss, self.multi_readreg, self.mac = loss, multi_readreg, mac
        self.transport = None
        self.regs: dict[int, int] = {}
        xml = XML.format(vendor=vendor, model=model, MONO8=MONO8, BAYER_RG8=BAYER_RG8, RGB8=RGB8, **{k: hex(v) for k, v in globals().items() if k.startswith("R_")}).encode()
        if zipped:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr("opcare_OV-GE1300.xml", xml)
            self.xml_file, self.xml_name = buf.getvalue(), "opcare_OV-GE1300.zip"
        else:
            self.xml_file, self.xml_name = xml, "opcare_OV-GE1300.xml"
        self.width, self.height, self.fps, self.pixel_format, self.packet_size = width, height, fps, pixel_format, packet_size
        self.temperature = 41.5
        self.status_flags = 0
        self.lines = 0b10
        self.acquiring = False
        self.frames = 0
        self.block_id = 0
        self.controller: tuple | None = None
        self.ccp = 0
        self.last_heartbeat = 0.0
        self.heartbeat_ms = 3000
        self.scda, self.scp = 0, 0
        self.scpd = 0
        self.writes: list[tuple[str, int, int]] = []       # (from ip, address, value): every write, by anyone
        self.commands: list[tuple[str, str]] = []          # (from ip, command name)
        self.resend: dict[tuple[int, int], bytes] = {}
        self.stream_task: asyncio.Task | None = None
        self.stats = {"frames_sent": 0, "packets_sent": 0, "packets_dropped": 0, "resent": 0, "denied": 0}
        self.t0 = time.monotonic()

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> "GigeCamera":
        loop = asyncio.get_running_loop()
        self.transport, _ = await loop.create_datagram_endpoint(lambda: self, sock=udp_socket(self.host, self.port))
        self.port = self.transport.get_extra_info("sockname")[1]
        self.hb_task = asyncio.create_task(self._heartbeat_watch())
        return self

    async def stop(self) -> None:
        for t in (self.stream_task, getattr(self, "hb_task", None)):
            if t:
                t.cancel()
                await asyncio.gather(t, return_exceptions=True)
        if self.transport:
            self.transport.close()

    def start_streaming(self, destination: tuple[str, int], controller_ip: str = "10.0.0.5") -> None:
        """What a vision application does: take control, set the stream destination, start acquisition."""
        self.controller, self.ccp, self.last_heartbeat = (controller_ip, 0), 2, time.monotonic()
        self.heartbeat_ms = 1_000_000_000                       # the 'application' is not simulated: it never times out
        self.scda, self.scp = struct.unpack(">I", bytes(int(x) for x in destination[0].split(".")))[0], destination[1]
        self._acquisition(True)

    def stop_streaming(self) -> None:
        self._acquisition(False)

    def release(self) -> None:
        self._acquisition(False)
        self.controller, self.ccp = None, 0

    # ------------------------------------------------------------------ registers
    def _bootstrap(self) -> dict[int, int]:
        ip = struct.unpack(">I", bytes(int(x) for x in self.host.split(".")))[0]
        tick = 1_000_000_000
        return {0x0000: 0x00020001, 0x0004: 0x80000001, 0x0008: struct.unpack(">H", self.mac[:2])[0], 0x000C: struct.unpack(">I", self.mac[2:])[0],
                0x0010: 0x80000007, 0x0014: 0x00000005, 0x0024: ip, 0x0034: 0xFFFFFF00, 0x0044: ip & 0xFFFFFF00 | 1,
                0x0600: 1, 0x0900: 0, 0x0904: 1, 0x0934: 0xF8400007 if self.multi_readreg else 0xF8400006, 0x0938: self.heartbeat_ms,
                0x093C: tick >> 32, 0x0940: tick & 0xFFFFFFFF, 0x0A00: self.ccp,
                0x0A10: (self.controller[1] if self.controller else 0), 0x0A14: (self._ipint(self.controller[0]) if self.controller else 0),
                0x0D00: self.scp, 0x0D04: self.packet_size, 0x0D08: self.scpd, 0x0D18: self.scda,
                R_WIDTH: self.width, R_HEIGHT: self.height, R_OFFX: 0, R_OFFY: 0, R_PIXFMT: self.pixel_format, R_ACQ_MODE: 1,
                R_ACQ_STATUS: int(self.acquiring), R_FRAME_RATE: struct.unpack(">I", struct.pack(">f", self.fps))[0],
                R_EXPOSURE_US: 8000, R_GAIN_CENTI: 350, R_TEMP: int(round(self.temperature * 10)) & 0xFFFFFFFF,
                R_TRIGGER_MODE: 0, R_LINE_STATUS: self.lines, R_FRAMES: self.frames & 0xFFFFFFFF, R_STATUS_FLAGS: self.status_flags,
                R_SENSOR_W: 1280, R_SENSOR_H: 1024}

    @staticmethod
    def _ipint(ip: str) -> int:
        return struct.unpack(">I", bytes(int(x) for x in ip.split(".")))[0]

    def _memory(self) -> bytearray:
        mem = bytearray(0x0A00)
        for a, v in self._bootstrap().items():
            if a < 0x0A00:
                mem[a:a + 4] = struct.pack(">I", v)
        for a, s, n in ((0x48, self.vendor, 32), (0x68, self.model, 32), (0x88, "1.2.0 (sim)", 32), (0xA8, "Opcare test camera", 48),
                        (0xD8, self.serial, 16), (0xE8, self.user_name, 16)):
            mem[a:a + n] = s.encode()[:n - 1].ljust(n, b"\x00")
        url = f"Local:{self.xml_name};{XML_ADDR:x};{len(self.xml_file):x}".encode()
        mem[0x200:0x200 + len(url)] = url
        return mem

    def read_bytes(self, address: int, length: int) -> bytes | None:
        if address + length <= 0x0A00:
            return bytes(self._memory()[address:address + length])
        if XML_ADDR <= address and address + length <= XML_ADDR + len(self.xml_file) + 4:
            off = address - XML_ADDR
            return self.xml_file[off:off + length].ljust(length, b"\x00")
        regs = self._bootstrap()
        out = b""
        for a in range(address, address + length, 4):
            if a not in regs:
                return None
            out += struct.pack(">I", regs[a])
        return out

    def _access_denied(self, ip: str, write: bool) -> bool:
        if self.controller is None:
            return False
        if ip == self.controller[0]:
            return False
        return write or bool(self.ccp & 1)                       # others may read unless the controller took exclusive access

    # ------------------------------------------------------------------ GVCP
    def datagram_received(self, data: bytes, addr) -> None:
        if len(data) < 8 or data[0] != 0x42:
            return
        flags, cmd, length, rid = data[1], *struct.unpack(">HHH", data[2:8])
        payload = data[8:8 + length]
        ip = addr[0]
        if self.controller and ip == self.controller[0]:
            self.last_heartbeat = time.monotonic()

        def ack(status: int, answer: int, body: bytes = b"") -> None:
            self.transport.sendto(struct.pack(">HHHH", status, answer, len(body), rid) + body, addr)

        if cmd == 0x0002:                                        # DISCOVERY
            self.commands.append((ip, "DISCOVERY"))
            ack(0, 0x0003, bytes(self._memory()[:0xF8]))
        elif cmd == 0x0080:                                      # READREG
            self.commands.append((ip, "READREG"))
            addrs = [struct.unpack(">I", payload[k:k + 4])[0] for k in range(0, len(payload) - 3, 4)]
            if len(addrs) > 1 and not self.multi_readreg:
                return ack(0x8002, 0x0081)
            if self._access_denied(ip, False):
                self.stats["denied"] += 1
                return ack(0x8006, 0x0081)
            regs = self._bootstrap()
            out = b""
            for a in addrs:
                if a not in regs:
                    return ack(0x8003, 0x0081, out)
                out += struct.pack(">I", regs[a])
            ack(0, 0x0081, out)
        elif cmd == 0x0084:                                      # READMEM
            self.commands.append((ip, "READMEM"))
            a, _, n = struct.unpack(">IHH", payload[:8])
            if self._access_denied(ip, False):
                self.stats["denied"] += 1
                return ack(0x8006, 0x0085)
            b = self.read_bytes(a, n)
            if b is None or n > 536 or n % 4:
                return ack(0x8003 if b is None else 0x8002, 0x0085)
            ack(0, 0x0085, struct.pack(">I", a) + b)
        elif cmd == 0x0082:                                      # WRITEREG
            self.commands.append((ip, "WRITEREG"))
            pairs = [struct.unpack(">II", payload[k:k + 8]) for k in range(0, len(payload) - 7, 8)]
            for i, (a, v) in enumerate(pairs):
                self.writes.append((ip, a, v))
                st = self._write(ip, a, v)
                if st:
                    return ack(st, 0x0083, struct.pack(">HH", 0, i))
            ack(0, 0x0083, struct.pack(">HH", 0, len(pairs)))
        elif cmd == 0x0086:                                      # WRITEMEM
            self.commands.append((ip, "WRITEMEM"))
            a = struct.unpack(">I", payload[:4])[0]
            data = payload[4:]
            for k in range(0, len(data) - 3, 4):
                v = struct.unpack(">I", data[k:k + 4])[0]
                self.writes.append((ip, a + k, v))
                st = self._write(ip, a + k, v)
                if st:
                    return ack(st, 0x0087, struct.pack(">HH", 0, k))
            ack(0, 0x0087, struct.pack(">HH", 0, len(data)))
        elif cmd == 0x0040:                                      # PACKETRESEND (no ack)
            self.commands.append((ip, "PACKETRESEND"))
            if len(payload) >= 12:
                _, block, first, last = struct.unpack(">HHII", payload[:12])
                for pid in range(first & 0xFFFFFF, (last & 0xFFFFFF) + 1):
                    pkt = self.resend.get((block, pid))
                    if pkt:
                        self._send_stream(pkt, force=True)
                        self.stats["resent"] += 1
        else:
            self.commands.append((ip, f"0x{cmd:04x}"))
            ack(0x8001, cmd + 1)

    def _write(self, ip: str, a: int, v: int) -> int:
        if a == 0x0A00:                                          # CCP: take or give up control
            if self.controller and ip != self.controller[0] and v:
                return 0x8006
            if v & 3:
                self.controller, self.ccp, self.last_heartbeat = (ip, 0), v & 3, time.monotonic()
            else:
                self.release()
            return 0
        if self._access_denied(ip, True) or self.controller is None:
            return 0x8006
        if a == 0x0938:
            self.heartbeat_ms = v
        elif a == 0x0D00:
            self.scp = v & 0xFFFF
        elif a == 0x0D04:
            self.packet_size = max(576, min(9000, v & 0xFFFF))
        elif a == 0x0D08:
            self.scpd = v
        elif a == 0x0D18:
            self.scda = v
        elif a == R_WIDTH:
            self.width = max(16, min(1280, v))
        elif a == R_HEIGHT:
            self.height = max(16, min(1024, v))
        elif a == R_PIXFMT:
            if v not in (MONO8, BAYER_RG8, RGB8):
                return 0x8002
            self.pixel_format = v
        elif a == R_FRAME_RATE:
            self.fps = max(1.0, min(120.0, struct.unpack(">f", struct.pack(">I", v))[0]))
        elif a == R_ACQ_START:
            self._acquisition(True)
        elif a == R_ACQ_STOP:
            self._acquisition(False)
        elif a in (R_ACQ_MODE, R_EXPOSURE_US, R_GAIN_CENTI, R_TRIGGER_MODE, R_OFFX, R_OFFY, 0x0944):
            pass
        else:
            return 0x8004
        return 0

    async def _heartbeat_watch(self) -> None:
        while True:
            await asyncio.sleep(0.2)
            if self.controller and time.monotonic() - self.last_heartbeat > self.heartbeat_ms / 1000:
                self.release()                                   # the application went away: control is free again

    # ------------------------------------------------------------------ GVSP
    def _acquisition(self, on: bool) -> None:
        if on and not self.acquiring:
            self.acquiring = True
            self.stream_task = asyncio.ensure_future(self._stream())
        elif not on and self.acquiring:
            self.acquiring = False
            if self.stream_task:
                self.stream_task.cancel()
                self.stream_task = None

    def _send_stream(self, pkt: bytes, force: bool = False) -> None:
        if not self.scda or not self.scp:
            return
        if not force and self.loss and random.random() < self.loss:
            self.stats["packets_dropped"] += 1
            return
        dest = (".".join(str(b) for b in struct.pack(">I", self.scda)), self.scp)
        self.stats["packets_sent"] += 1
        self.stream_sock.sendto(pkt, dest)

    async def _stream(self) -> None:
        import socket
        self.stream_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        no_connreset(self.stream_sock)
        self.stream_sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(self.host))
        self.stream_sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
        self.stream_sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        self.stream_sock.bind((self.host, 0))
        start = time.monotonic()
        n = 0
        try:
            while self.acquiring:
                self._frame()
                n += 1
                await asyncio.sleep(max(0.0, start + n / self.fps - time.monotonic()))
        finally:
            self.stream_sock.close()

    def _frame(self) -> None:
        self.block_id = self.block_id % 0xFFFF + 1
        self.frames += 1
        bid = self.block_id
        bpp = (self.pixel_format >> 16) & 0xFF
        size = self.width * self.height * bpp // 8
        chunk = self.packet_size - 20 - 8 - 8
        ts = int((time.monotonic() - self.t0) * 1e9)
        self.resend = {k: v for k, v in self.resend.items() if (bid - k[0]) % 0xFFFF < 4}
        leader = struct.pack(">HHI", 0, bid, (1 << 24) | 0) + struct.pack(">HHQIIIIIHH", 0, 0x0001, ts, self.pixel_format,
                                                                         self.width, self.height, 0, 0, 0, 0)
        packets = [leader]
        pattern = bytes((i * 7 + self.frames) & 0xFF for i in range(chunk))
        pid = 1
        for off in range(0, size, chunk):
            body = pattern[:min(chunk, size - off)]
            packets.append(struct.pack(">HHI", 0, bid, (3 << 24) | pid) + body)
            pid += 1
        packets.append(struct.pack(">HHI", 0, bid, (2 << 24) | pid) + struct.pack(">HHI", 0, 0x0001, self.height))
        for i, p in enumerate(packets):
            self.resend[(bid, i)] = p
            self._send_stream(p)
        self.stats["frames_sent"] += 1
        self.temperature = 41.5 + 2 * math.sin(time.monotonic() / 30)


async def _main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=GVCP_PORT)
    ap.add_argument("--stream", help="start streaming at once to group:port, as if a vision application controlled the camera")
    ap.add_argument("--size", default="640x480")
    ap.add_argument("--fps", type=float, default=20.0)
    ap.add_argument("--loss", type=float, default=0.0)
    ap.add_argument("--no-multi-readreg", action="store_true")
    a = ap.parse_args()
    w, h = (int(x) for x in a.size.split("x"))
    cam = await GigeCamera(a.host, a.port, width=w, height=h, fps=a.fps, loss=a.loss, multi_readreg=not a.no_multi_readreg).start()
    if a.stream:
        g, _, p = a.stream.rpartition(":")
        cam.start_streaming((g, int(p)))
    print(f"GigE Vision camera {cam.model} {cam.serial} on {a.host}:{cam.port}" + (f", streaming to {a.stream}" if a.stream else ""), flush=True)
    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        await cam.stop()


if __name__ == "__main__":
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass
