# Raspberry Pi Thread sensor collector

Python receiver for the Pro Micro nRF52840 moisture sensor firmware on the
[`nrf_moisture_node` branch](https://github.com/abdul2k10023/Agri_node/tree/nrf_moisture_node),
version 2 handshake with ten raw charging times per DATA packet. This repository contains the Pi
collector, tests and a systemd unit, not RCP firmware or OTBR installation code.

## Requirements

- Raspberry Pi with Python 3 and working IPv6 networking.
- OTBR running with its SRP server and mDNS advertising proxy enabled.
- Sensor attached to the same Thread network and advertising `_moisture._udp`.
- Debian/Raspberry Pi OS package `python3-zeroconf` (tested with 0.47.3).

## Install and run

For the current Pi Zero 2 W with Docker OTBR and a UART RCP, follow the
[complete Pi command sequence](#complete-pi-command-sequence) below.

```bash
git clone git@github.com:abdul2k10023/pi_sensor_collector.git
cd pi_sensor_collector
sudo apt-get install python3-zeroconf
python3 -u sensor_collector.py 2>&1 | tee -a sensor_collector.log
```

Defaults are Thread interface `wpan0`, discovery uplink `wlan0`, and UDP port
4242. Override interfaces when needed:

```bash
python3 -u sensor_collector.py --interface wpan0 --discovery-interface wlan0
```

Stop the service before running a foreground collector: only one instance can
bind UDP port 4242. Ctrl+C stops a foreground collector. See
[boot startup](#boot-startup-with-systemd) to install the system service.
The collector does not create or change the Thread dataset.

If retaining the earlier home-directory command, back up the old script, copy
this repository's `sensor_collector.py` to `~/sensor_collector.py`, and run:

```bash
python3 -u ~/sensor_collector.py 2>&1 | tee -a ~/sensor_collector.log
```

## Complete Pi command sequence

Run these on the Pi as your normal user. The OTBR container is named `otbr`.
The radio connects through `/dev/ttyAMA0` at 115200 baud without RTS/CTS.
OTBR uses `wlan0` for Wi-Fi and `wpan0` for Thread.

### 0. Install OTBR on a fresh Pi

If `sudo docker container inspect otbr` already succeeds, continue at step 1.
For a fresh 64-bit Raspberry Pi OS installation, use the [RCP setup guide][rcp]
to build and flash the UART RCP and connect it to the Pi. From that checkout,
copy the two Pi installers to the Pi, substituting your SSH destination:

```bash
scp radio_rcp/pi-configure-uart.sh radio_rcp/pi-install-otbr.sh abdul@192.168.178.30:
```

On the Pi, configure the UART and reboot:

```bash
sudo bash ~/pi-configure-uart.sh
sudo reboot
```

Reconnect to the Pi with the RCP powered and wired. Install and start the
prebuilt OTBR container:

```bash
sudo modprobe tun
sudo bash ~/pi-install-otbr.sh
```

The installer records the selected image digest in `/etc/otbr/image` and
keeps OTBR data in `/var/lib/otbr`. Continue with the radio checks below,
then use step 2 for lab provisioning or load your intended dataset.

[rcp]: https://github.com/abdul2k10023/Agri_node/tree/radio_rcp/radio_rcp

### 1. Start OTBR and confirm the radio works

```bash
sudo systemctl start docker
sudo docker start otbr
sudo docker ps --filter name=otbr
sudo docker logs --tail 80 otbr
sudo docker exec otbr ot-ctl version
sudo docker exec otbr ot-ctl state
```

If startup is still in progress, repeat the final commands after a few seconds.
Do not proceed past Spinel timeouts, missing radio capabilities, or container
restart loops: resolve firmware/power/wiring first. `disabled` with successful
CLI responses can simply mean the Thread network has not been started.

Read the current non-secret network settings before deciding whether setup is
needed:

```bash
sudo docker exec otbr ot-ctl networkname
sudo docker exec otbr ot-ctl channel
sudo docker exec otbr ot-ctl panid
sudo docker exec otbr ot-ctl extpanid
sudo docker exec otbr ot-ctl prefix meshlocal
sudo docker exec otbr ot-ctl srp server state
```

The Pi was configured for `MoistNodeDemo` on 2026-11-29 and verified as `leader`
with SRP `running`. Its previous dataset/state backup is
`/var/backups/pi-sensor-network-ubj327kx`. On this configured Pi, skip step 2
and use the normal startup commands.

### 2. Optional first-time lab network provisioning

**This changes the Thread network. Run only when intentionally creating the
lab network for the unchanged `nrf_moisture_node` firmware at `28c139e`. Do not
run against an existing network you want to preserve.** These commands are
documented for you to execute; the collector does not run them.

Both sides must use the same network configuration. The key below is the
public demonstration key already present in that firmware, not a private key
read from your Pi. If your sensor settings differ, align the dataset instead
of copying these lab values.

The repository includes a reproducible helper for this exact lab setup:

```bash
cd "$HOME/pi_sensor_collector"
sudo python3 configure_lab_network.py
```

It checks the current lab parameters, avoids regenerating a matching dataset,
backs up the previous dataset/state in a private directory under
`/var/backups/pi-sensor-network-*`, and enables Thread/SRP. It changes an
unmatched network, so the warning above applies. It does not install OTBR,
reboot, build firmware or start the collector. The equivalent manual commands
follow; use the helper or the manual block, not both.

```bash
sudo docker exec otbr ot-ctl thread stop
sudo docker exec otbr ot-ctl ifconfig down
sudo docker exec otbr ot-ctl dataset init new
sudo docker exec otbr ot-ctl dataset networkname MoistNodeDemo
sudo docker exec otbr ot-ctl dataset channel 15
sudo docker exec otbr ot-ctl dataset panid 0x1234
sudo docker exec otbr ot-ctl dataset extpanid 1111111122222222
sudo docker exec otbr ot-ctl dataset networkkey 00112233445566778899aabbccddeeff
sudo docker exec otbr ot-ctl dataset meshlocalprefix fdde:ad00:beef:0::
sudo docker exec otbr ot-ctl dataset commit active
```

PAN ID `0x1234` is decimal 4660. The mesh-local prefix above matches the pinned
sensor's default prefix. `dataset init new` generates the other operational
dataset fields; it must not be repeated as a daily startup command. The existing
container persists its dataset under `/var/lib/otbr` on the Pi.

### 3. Start Thread and enable SRP

After provisioning, or when restarting an already provisioned network:

```bash
sudo docker exec otbr ot-ctl ifconfig up
sudo docker exec otbr ot-ctl thread start
sudo docker exec otbr ot-ctl srp server enable
sudo docker exec otbr ot-ctl state
sudo docker exec otbr ot-ctl srp server state
ip -6 addr show dev wpan0
```

Allow time for role election/attachment. A lone border router should normally
become `leader`; `router` is also an attached role in a larger network. SRP
should report `running` once active; transient `stopped` while waiting for
network readiness is not a registered sensor. Repeat the state checks rather
than regenerating the dataset. The image must include its SRP advertising proxy
for registered services to appear through mDNS on `wlan0`.

Now power the sensor running the `nrf_moisture_node` image. It should attach as a
child and register its service. These read-only commands show progress:

```bash
sudo docker exec otbr ot-ctl child table
sudo docker exec otbr ot-ctl srp server host
sudo docker exec otbr ot-ctl srp server service
```

Empty child/service listings are expected before the sensor is ready. A child
entry confirms attachment, not receipt of application readings. Look for a
`moist-...` service with type `_moisture._udp` and port 4242.

### 4. Get or update this collector

```bash
sudo apt-get update
sudo apt-get install -y git python3-zeroconf
cd "$HOME"
if [ ! -d pi_sensor_collector ]; then
    git clone https://github.com/abdul2k10023/pi_sensor_collector.git
fi
cd "$HOME/pi_sensor_collector"
git switch main
git pull --ff-only origin main
python3 -m unittest discover -v
```

HTTPS avoids requiring a GitHub SSH key on the Pi. If GitHub requests repository
authentication, use your authorized GitHub access; do not copy private SSH keys
from another computer. If the target directory exists but is not this Git
checkout, inspect it instead of cloning over it.

### 5. Run exactly one collector

Stop the previous collector with Ctrl+C in its terminal first. You can inspect
running processes and UDP ownership without killing anything:

```bash
pgrep -af '[s]ensor_collector.py'
sudo ss -lunp 'sport = :4242'
```

Then start from the cloned repository:

```bash
cd "$HOME/pi_sensor_collector"
python3 -u sensor_collector.py --interface wpan0 --discovery-interface wlan0 2>&1 | tee -a "$HOME/sensor_collector.log"
```

This uses the versioned repository copy, so the separate old
`~/sensor_collector.py` does not need updating. Expect `Discovered`, `OPEN`,
`OPEN_ACK`, then `DATA version=2 ... us=62,63,61,62,63,62,61,62,63,62` messages once the sensor is ready. The first
batch follows the handshake; later batches follow the sensor's announced interval.
With no sensor, a discovery/listening message without readings is normal.

From a second terminal you can watch the log:

```bash
tail -f "$HOME/sensor_collector.log"
```

Ctrl+C stops the foreground collector. For automatic operation, stop this
foreground process and install the service below. For manual subsequent runs,
use steps 1, 3 and 5; use step 4 when updating software.
**Do not repeat step 2** for an already configured network.

## Boot startup with systemd

The supplied unit targets this Pi's user `abdul` and checkout
`/home/abdul/pi_sensor_collector`. Adjust `User`, `WorkingDirectory`, `ExecStart`
and the log path if installing for another user. It runs Python as `abdul`, starts
at boot and restarts after exit with a ten-second delay. It waits for the network
and Docker startup order; if `wpan0` is not available yet, Python exits and
systemd retries. It does not regenerate the dataset or change radio settings.

After updating the checkout (step 4), stop any foreground collector and run:

```bash
cd "$HOME/pi_sensor_collector"
sudo systemctl enable --now docker
sudo docker update --restart unless-stopped otbr
sudo docker start otbr
sudo install -m 0644 systemd/sensor-collector.service /etc/systemd/system/sensor-collector.service
sudo systemctl daemon-reload
sudo systemctl enable --now sensor-collector.service
sudo systemctl status sensor-collector.service --no-pager
tail -f "$HOME/sensor_collector.log"
```

Docker restores the existing OTBR container after boot unless it was explicitly
stopped. After deliberately stopping it, use `sudo docker start otbr` to resume.
The collector can stay running while sensors are absent. A listening message
without DATA is expected until a sensor attaches, registers and opens a session.
After reboot, check OTBR `state` and `srp server state` using the earlier commands.

The service logs both to the journal and `/home/abdul/sensor_collector.log`.
The file rotates at 5 MiB with three backups (`.1`, `.2`, `.3`); existing log
contents are retained. The Python `--log-file PATH` option controls file logging;
without it, only the console/journal receives logs. Do not pipe the service through
`tee` or run another collector on port 4242.

```bash
# Check, stop or restart the collector:
systemctl is-enabled sensor-collector.service
systemctl is-active sensor-collector.service
sudo systemctl stop sensor-collector.service
sudo systemctl restart sensor-collector.service
# View sensor file logs and service/startup errors:
tail -n 100 "$HOME/sensor_collector.log"
sudo journalctl -u sensor-collector.service -n 100 --no-pager
sudo journalctl -u sensor-collector.service -f
# Check or restart OTBR:
sudo docker ps --filter name=otbr
sudo docker logs --tail 80 otbr
sudo docker start otbr
```

To deploy later code updates:

```bash
cd "$HOME/pi_sensor_collector"
git pull --ff-only origin main
python3 -m unittest discover -v
sudo install -m 0644 systemd/sensor-collector.service /etc/systemd/system/sensor-collector.service
sudo systemctl daemon-reload
sudo systemctl restart sensor-collector.service
```

### Troubleshooting and stopping

```bash
# Radio/container errors:
sudo docker logs --tail 100 otbr
# Sensor registration and attachment:
sudo docker exec otbr ot-ctl state
sudo docker exec otbr ot-ctl child table
sudo docker exec otbr ot-ctl srp server service
# Stop OTBR only when you intend to stop border-router operation:
sudo docker stop otbr
```

If the child table stays empty, check the flashed sensor image, power and shared
dataset. If the child attaches but no service is registered, check the sensor's
SRP status and server state. If SRP lists the service but the collector does not
discover it, check OTBR's advertising proxy and the `wlan0` discovery interface.
If `ERROR busy` appears after a collector restart, the sensor may still belong
to its earlier IPv6 endpoint until its 15-minute session timeout expires.

References: [OpenThread dataset CLI](https://openthread.io/reference/cli/commands#dataset)
and [SRP server/client setup](https://openthread.io/reference/cli/concepts/srp).

## Protocol

1. Browse `_moisture._udp.local.` through OTBR's mDNS proxy.
2. Resolve IPv6 endpoints for `moist-<16 lowercase hexadecimal node ID>` with
   TXT `version=2`. Older advertisements are ignored.
3. Send `OPEN version=2 request=NUMBER` from one persistent
   UDP socket; retry the same request every five seconds until acknowledged.
4. Accept `OPEN_ACK version=2` and track the returned session and `interval_ms`
   per sensor. Supported intervals are 1000..1200000 ms (one second to twenty minutes).
5. Receive ten raw charging times, log each new sequence, and send `DATA_ACK`.

Example exchange:

```text
OPEN version=2 request=42
OPEN_ACK version=2 request=42 session=123 interval_ms=1200000 node=0123456789abcdef
DATA version=2 node=0123456789abcdef session=123 seq=1 status=0 us=62,63,61,62,63,62,61,62,63,62
DATA_ACK session=123 seq=1
```

The sensor sends the first ten-sample batch after OPEN, then every 1200000 ms
(20 minutes), announced in OPEN_ACK. No per-batch request is needed. There are
no medium labels, averages or percentages. Samples are raw charging times in
microseconds in acquisition order, retaining the 16 MHz timer resolution. For
example, 129 ticks is transmitted and logged as 8.0625 us; failed samples are -1. The sensor uses COMP VDD/2, a 16 MHz hardware
timer, 10 ms discharge and a 10000 us timeout.

DATA validation requires exactly ten comma-separated microsecond values, each 0..10000
in increments of 0.0625 us (1/16 us)
or -1 for failure; status is a signed 32-bit integer <= 0. Status zero requires
all ten measurements valid. Failed or partially failed batches are logged and
acknowledged, retaining each -1. SRP TXT, OPEN and OPEN_ACK retain version 2;
DATA_ACK is unchanged. Earlier averaged DATA and version 1 packets are rejected.
This is a prototype schema change: deploy the matching firmware and collector
together, with no legacy-format compatibility.

At 20-minute intervals one node produces 72 log records / 720 raw values
per day. The collector stores session metadata rather than readings in RAM.
The rotating log is bounded to 5 MiB plus three backups (~20 MiB); archived logs
are extra disk usage. Missing-DATA recovery occurs 22 minutes after the last
new DATA (20-minute interval plus 120-second grace).

To start a fresh capture while preserving the previous current log:

```bash
sudo systemctl stop sensor-collector
cp ~/sensor_collector.log ~/sensor_collector-$(date +%Y%m%d-%H%M%S).log
truncate -s 0 ~/sensor_collector.log
sudo systemctl start sensor-collector
tail -f ~/sensor_collector.log
```

Application authentication/encryption is not implemented. Session IDs are
correlation values, not credentials.

Duplicate DATA packets are acknowledged again without logging another reading.
Unanswered OPEN requests can try other advertised IPv6 addresses. A lost
OPEN_ACK is recovered by repeating OPEN. The missing-DATA deadline is the
sensor interval plus two minutes: seven minutes for a five-minute sensor, or
four minutes for a two-minute sensor. The initial deadline starts at a new
session's OPEN_ACK; each new DATA sequence restarts it. Duplicate DATA and ACKs
do not extend it. Recovery retries the same OPEN every five seconds until ACK.
If ACK arrives but DATA still does not, another recovery cycle is allowed after
one more interval plus grace, rather than repeatedly reopening every poll.

A rebooted sensor creates a new session and resets its sequence to 1 after OPEN;
logs show OPEN, OPEN_ACK with the new session/interval, and then DATA. Until the
missing-DATA deadline, an unchanged advertisement/address need not produce a
log entry. OPEN/OPEN_ACK are not sent periodically during a healthy session.
Service addresses are periodically resolved again. Up to 64 sensor sessions are
tracked independently. Malformed or out-of-range packets are ignored.

## Tests

```bash
python3 -m unittest discover -v
```

The 19 protocol tests use fake sockets and do not contact sensors or alter the
network. They cover discovery-to-OPEN, retries, lost ACKs, duplicate handling,
bad values, DATA v2 averages/percentages, failure sentinels, old-format rejection,
session recovery, per-sensor intervals, duplicate deadline handling, multiple
sensors and rejection of legacy control/discovery. Run them on each target
after updates; they do not prove end-to-end radio/sensor operation.


The stale undiscovered-session retention limit also accommodates the longest
supported interval plus recovery grace, preventing early eviction during a
temporary discovery gap. Deploy this collector update before expecting
OPEN_ACK with interval_ms=1200000 to be accepted.

## Push batches to the Linux PC

The optional moisture-push service reads newly appended DATA records, including
retained rotations, and checkpoints each file offset in the same SQLite transaction
as its pending batches. It reads completed records from the existing log every
five seconds. The collector can acknowledge Thread packets independently of the PC.
The sender posts up to 100 batches per HTTPS request and removes them from SQLite
only after a successful acknowledgement. Retries back off to five minutes.
Keep the SQLite file on persistent storage and monitor free space during long outages.

Deploy push_batches.py and the matching sensor_collector.py in ~/moisture-push
on the Pi. Under ~/.config/moisture-push (mode 0700), install the PC's public
server.crt, its scoped token (mode 0600), and a file named url containing the full
HTTPS /rpc/submit_batches URL. Copy credentials over an authenticated channel.
Install systemd/moisture-push.service in /etc/systemd/system, then run:

    sudo systemctl daemon-reload
    sudo systemctl enable --now moisture-push
    journalctl -u moisture-push -n 20
    python3 -c 'import sqlite3,os; print(sqlite3.connect(os.path.expanduser("~/.local/state/moisture-push/outbox.sqlite")).execute("select count(*) from pending").fetchone()[0])'

A repeated node/session/sequence with identical data is acknowledged by the PC.
A conflicting payload remains queued for investigation.
