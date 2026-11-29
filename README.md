# Raspberry Pi Thread sensor collector

Python receiver for the Pro Micro nRF52840 moisture sensor firmware on the
[`nrf_moisture_node` branch](https://github.com/abdul2k10023/Agri_node/tree/nrf_moisture_node),
protocol implementation commit `28c139e`. This repository contains only the Pi
collector and its tests, not RCP firmware or OTBR installation code.

## Requirements

- Raspberry Pi with Python 3 and working IPv6 networking.
- OTBR running with its SRP server and mDNS advertising proxy enabled.
- Sensor attached to the same Thread network and advertising `_moisture._udp`.
- Debian/Raspberry Pi OS package `python3-zeroconf` (tested with 0.47.3).

## Install and run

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

Stop the old collector before starting this one: only one instance can bind UDP
port 4242. No systemd service or automatic restart is installed. Ctrl+C stops
the collector. Configure log rotation separately for long-running deployments.
The collector does not create or change the Thread dataset.

If retaining the earlier home-directory command, back up the old script, copy
this repository's `sensor_collector.py` to `~/sensor_collector.py`, and run:

```bash
python3 -u ~/sensor_collector.py 2>&1 | tee -a ~/sensor_collector.log
```

## Protocol

1. Browse `_moisture._udp.local.` through OTBR's mDNS proxy.
2. Resolve IPv6 endpoints for `moist-<16 lowercase hexadecimal node ID>` with
   TXT `version=1`.
3. Send `OPEN version=1 request=NUMBER interval_ms=300000` from one persistent
   UDP socket; retry the same request every five seconds until acknowledged.
4. Accept `OPEN_ACK` and track the returned session per sensor.
5. Receive five raw charge times, log each new sequence, and send `DATA_ACK`.

Example exchange:

```text
OPEN version=1 request=42 interval_ms=300000
OPEN_ACK version=1 request=42 session=123 interval_ms=300000 node=0123456789abcdef
DATA version=1 node=0123456789abcdef session=123 seq=1 status=0 us=51,52,50,51,53
DATA_ACK session=123 seq=1
```

The sensor sends the first batch after OPEN, then every five minutes. No request
is required for each batch. Failed sensor samples are `-1`, and a negative
status denotes a measurement error. No calibration, averaging or application
authentication/encryption is performed. Session IDs are correlation values,
not credentials.

Duplicate DATA packets are acknowledged again without logging another reading.
Unanswered OPEN requests can try other advertised IPv6 addresses. A lost
OPEN_ACK is recovered by repeating OPEN. After 11 minutes without accepted
traffic, the collector reopens the session. Service addresses are periodically
resolved again. Up to 64 sensor sessions are tracked independently. Malformed
or out-of-range packets are ignored. Legacy multicast DISCOVER from the
experimental `sensor_node` firmware is also supported.

## Tests

```bash
python3 -m unittest discover -v
```

The 11 protocol tests use fake sockets and do not contact sensors or alter the
network. They cover discovery-to-OPEN, retries, lost ACKs, duplicate handling,
bad values, session recovery, multiple sensors and legacy discovery. They passed
on Windows and the Pi. The real discovery library also initialized on the Pi;
end-to-end sensor readings remain to be validated when the sensor is ready.
