# DICOM connector (`dicom`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.57, 12 rule 19 and 14a (draft.21). Operations monitoring for
imaging departments: PACS, modalities (CT, MR, CR, US …), RIS / modality worklists and DICOM routers.

- **Node health:** an association and C-ECHO to each node every scan — online and round-trip time; `dicom.node_down`
  when a node stops answering; refused associations reported with the reason (wrong AE title …).
- **Work counts by C-FIND:** Study Root or Patient Root (STUDY or SERIES level) and Modality Worklist queries with
  non-personal match keys (modality, date with `today` / `yesterday` / `last_7_days` / `this_month` in the site's time
  zone, station, AE title, status, description …). A tag is the number of matches, the instances they hold, or the
  minutes since the newest one. Large results stop at `max_matches` with C-CANCEL (quality 64, `LIMIT`).
- **Storage receiver:** modalities or a router send a copy of what they store; the connector reads each object's
  header up to the pixel data, counts it per modality, station and sender (images, studies, series, today's counts
  kept across restarts in `/data`, images per minute, seconds since the last one) and lets it go. Only configured
  callers (address and AE title) are accepted. Explicit and Implicit VR, deflated, big endian and the encapsulated
  (JPEG, JPEG-LS, JPEG 2000, RLE, HEVC …) transfer syntaxes.
- **Patient privacy (14a):** no query matches or asks for a patient or person; received headers are scrubbed; only
  counts and ages are published.
- **Read-only (12 rule 19):** as SCU only C-ECHO and C-FIND (with C-CANCEL); never C-STORE, C-MOVE, C-GET or
  N-services. As receiver it answers C-ECHO and acknowledges C-STORE.

**All Opcare's own code**, standard library only (plus tzdata for time zones).

Tests: `python -m pytest connectors/dicom/tests -q` with `tools/simulators/dicom_node.py` (a PACS / RIS with studies
and a worklist, and a modality that sends images). In CI (test-only): pynetdicom answers the connector's queries and
stores objects into its receiver; DCMTK's echoscu and findscu query the simulator, storescu sends to the receiver
and the connector counts DCMTK wlmscpfs' worklist.
