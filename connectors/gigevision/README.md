# GigE Vision connector (`gigevision`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.56 and 12 rule 18 (draft.21). Watches machine vision cameras
on production lines beside the vision application that controls them — inspection, measurement, code reading, robot
guidance — without disturbing it.

- **GVCP with monitor access:** discovery, READREG (several registers per command when the camera takes it, else one)
  and READMEM. The camera's identity (vendor, model, serial, user name, MAC, firmware), who controls it (free,
  controlled, exclusive; the controlling application's address), the stream destination and packet size.
- **GenICam features:** the camera's own description (zipped or plain XML from its memory, cached in `/data`) read
  as a node map: IntReg, MaskedIntReg, FloatReg, StringReg, StructReg, Integer, Float, Boolean, Enumeration, String,
  Converter, IntConverter, SwissKnife and IntSwissKnife with the GenApi formula language. Any readable feature can
  be a tag — device temperature, status flags, frame counters, exposure, gain, line status.
- **Stream health:** with `stream` set the connector joins the camera's multicast group (the one the vision application
  set) and measures frames per second, incomplete and skipped frames, lost packets, bandwidth, image size and pixel
  format from GVSP leaders and trailers (standard and extended IDs). Pixels are not kept.
- **Events:** `gige.control` when control changes hands, `gige.stream_down` when the stream stops.
- **Read-only (12 rule 18):** DISCOVERY, READREG, READMEM; never WRITEREG or WRITEMEM (so never control privilege),
  PACKETRESEND or ACTION.

**All Opcare's own code**, standard library only.

Tests: `python -m pytest connectors/gigevision/tests -q` with `tools/simulators/gige_camera.py` (a camera with GVCP,
control privilege, heartbeat, packet resend, GVSP streaming with loss, and its own GenICam XML). In CI (test-only):
the connector reads Aravis' fake GigE Vision camera, and the Aravis client controls and streams from our simulated
camera while the connector watches.
