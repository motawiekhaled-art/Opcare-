"""Run the command service's FAT on the software rig and write the record:
    python pilots/control-rig/run.py
The record goes to pilots/control-rig/out/fat-record.md and fat-record.json."""
import asyncio

from fat import OUT, run

if __name__ == "__main__":
    r = asyncio.run(run(print_rows=True))
    print(f"\n{r['passed']} passed, {r['failed']} failed. SHA-256 {r['sha256']}\nRecord: {OUT / 'fat-record.md'}")
