#!/usr/bin/env python3
"""Configure Docker OTBR for the public nrf_moisture_node demonstration dataset."""

import os
import pathlib
import re
import subprocess
import tempfile

CONTAINER = "otbr"
LAB_KEY = "00112233445566778899aabbccddeeff"  # Public firmware demonstration key.


def otctl(*arguments, allow_error=False):
    result = subprocess.run(
        ["docker", "exec", CONTAINER, "ot-ctl", *arguments],
        check=False, capture_output=True, text=True,
    )
    output = result.stdout.strip()
    if not allow_error and (result.returncode or re.search(r"^Error\b", output, re.M)):
        # Avoid printing command arguments: some dataset commands contain keys.
        raise RuntimeError(f"OTBR command failed: {output or result.stderr.strip()}")
    return "\n".join(line for line in output.splitlines() if line != "Done")


def main():
    if os.geteuid() != 0:
        raise SystemExit("Run with sudo on the Pi. This configures the public lab network.")
    backup = pathlib.Path(tempfile.mkdtemp(prefix="pi-sensor-network-", dir="/var/backups"))
    # Private backup directory; do not print dataset contents into terminal/logs.
    active = otctl("dataset", "active", "-x", allow_error=True)
    (backup / "active-dataset-before.txt").write_text(active + "\n")
    (backup / "state-before.txt").write_text(otctl("state") + "\n")
    (backup / "srp-before.txt").write_text(otctl("srp", "server", "state") + "\n")

    matches = (
        otctl("networkname") == "MoistNodeDemo"
        and otctl("channel") == "15"
        and otctl("panid").lower() == "0x1234"
        and otctl("extpanid").lower() == "1111111122222222"
        and otctl("prefix", "meshlocal").lower() == "fdde:ad00:beef:0::/64"
        and otctl("networkkey").lower() == LAB_KEY
    )
    if not matches:
        otctl("thread", "stop")
        otctl("ifconfig", "down")
        otctl("dataset", "init", "new")
        for field, value in (
            ("networkname", "MoistNodeDemo"), ("channel", "15"),
            ("panid", "0x1234"), ("extpanid", "1111111122222222"),
            ("networkkey", LAB_KEY), ("meshlocalprefix", "fdde:ad00:beef:0::"),
        ):
            otctl("dataset", field, value)
        otctl("dataset", "commit", "active")
        print("Committed MoistNodeDemo lab dataset.")
    else:
        print("Matching lab parameters already configured; dataset not regenerated.")
    otctl("ifconfig", "up")
    otctl("thread", "start")
    otctl("srp", "server", "enable")
    print("Thread and SRP enabled. Allow time for role election.")
    print("Backup:", backup)
    print("Thread state:", otctl("state"))
    print("SRP state:", otctl("srp", "server", "state"))


if __name__ == "__main__":
    main()
