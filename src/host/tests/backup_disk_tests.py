"""Run a second FAT implementation against the synthetic USB images."""
from pathlib import Path
import subprocess
import sys
import tempfile

with tempfile.TemporaryDirectory() as directory:
    subprocess.run([sys.argv[1], directory], check=True)
    for label in ("send", "receive", "backup"):
        image = Path(directory, label + ".img")
        if image.stat().st_size != 64 * 1024:
            raise ValueError(f"unexpected size for {label}")
        subprocess.run([sys.argv[2], "-n", image], check=True)
