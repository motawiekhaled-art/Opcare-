# File connector (`file`, 1.0.0)

Spec: `docs/connector-spec/CONNECTOR_SPEC.md` section 15.13 (draft.7; S3 draft.17). Reads **CSV, JSON and JSON Lines** files
that other systems export — data loggers and weather stations, laboratory and quality exports, SCADA and historian
reports, meter-reading files, PLC, robot and machine logs — from a **local or mounted folder, FTP, FTPS, SFTP or S3-compatible object storage** (AWS S3, MinIO, Ceph,
Wasabi, Cloudflare R2, Google Cloud Storage interoperability).

FTP / FTPS, CSV and JSON are the Python standard library; SFTP uses asyncssh (EPL-2.0, unmodified library). S3
is Opcare's own code: AWS Signature Version 4 signing (`fs.sigv4_headers`) and two GET requests, ListObjectsV2 and
GetObject with a Range header — no AWS SDK.

| File | Content |
|---|---|
| `fs.py` | Read-only backends: local folder (paths kept inside the root), FTP and FTPS (explicit TLS, protected data channel, MLSD or NLST + SIZE + MDTM, resume from an offset), SFTP (password or key, host-key pinning by SHA-256 fingerprint), S3 (bucket and key prefix, SigV4 with an optional session token, path-style or virtual-hosted requests, private CA). They can list and read only |
| `connector.py` | The connector: the two modes, CSV / JSON / JSON Lines parsing, read positions in `/data`, browse, test_connection, read_now |

Each entry in `acquisition.files[]` has a `pattern` (`lab/results_*.csv`; wildcards in the file name only) and a
`mode`:

- `latest` — the newest matching file, read again when it changes. CSV / JSON Lines: points read a column of the
  last row, or of the newest row whose `key_column` equals the point's `key`; JSON: points use a JSON pointer.
- `new_rows` — growing or rotating logs: only rows added since the last scan, in order, each with its own time;
  a line still being written waits until it ends; a file replaced by a shorter one starts again; positions are
  kept in `/data`, so a restart neither repeats nor loses rows. The first run reads the newest file only.

CSV options: `delimiter`, `header` / `columns`, `skip_rows`, `decimal` (`,` for European exports), `encoding`
(UTF-8 with or without BOM, Latin-1, Windows-1252, UTF-16), `time_column` with `time_format` (strptime) in
`time_zone`. Without a time column, values carry the file's modification time.

- **Read-only (spec 12 and 15.13):** the allow-list is CONNECT, LIST, STAT, READ, and the backends have no other
  operation: no file is written, renamed, moved or deleted, so the exporting system keeps its folder. Mount local
  folders read-only. Tests check the FTP, SFTP and S3 servers receive no write command.
- **Quality:** no matching file gives 4 with `NO_FILE`, a file over `max_file_mb` `FILE_TOO_LARGE`, a missing
  column `NO_COLUMN`, an empty cell 0 with `NULL`; a lost server gives 24 and reconnects with back-off.

Tests: `python -m pytest connectors/file/tests -q` — the same scenario (latest exports, a newer export, appended
and partial lines, rotation, JSON pointers, JSON Lines, restart without repeats, browse) on a local folder, FTP
and FTPS (pyftpdlib, MIT; pyOpenSSL for FTPS) and SFTP (asyncssh server) servers from
`tools/simulators/file_servers.py`, which record every command; all test-only. S3: the simulator's S3 server checks
every signature and records every request (GET only); the signing is checked against the AWS documentation's
example and botocore (Apache-2.0), and the connector reads a bucket on moto's S3 server (Apache-2.0) — test-only.
