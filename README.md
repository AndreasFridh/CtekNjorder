# CtekNjorder

A Home Assistant add-on that replaces the **CTEK Nanogrid Air**.

Like the original adapter it is the charger's meter: it connects to the
charger's own MQTT broker, impersonates the adapter, and reports your house's
per-phase current from Home Assistant. The charger balances its own load
against it. The add-on never sends a charging current, and shows what the
house, the car and the charger are doing.

The protocol it speaks is not documented by CTEK. It was reverse-engineered
from live captures: see **[PROTOCOL.md](PROTOCOL.md)**.

> **The charger's MQTT broker has no authentication.** Anyone who can reach it
> on your network can command your charging current or forge meter data. Keep it off untrusted
> network segments — see [SECURITY.md](SECURITY.md).

## Install

Add this repository in Home Assistant under **Settings → Add-ons → Add-on
Store → ⋮ → Repositories**:

```
https://github.com/AndreasFridh/CtekNjorder
```

Then install **CtekNjorder**, start it, and open its Web UI. Everything is
configured there, including a picker for your meter entities.

Requires Home Assistant OS or Supervised. It ships with `dry_run` on, so it
watches without reporting anything until you turn that off.

> Only one meter may report to a charger, so take the original adapter off
> the network first. Set your main fuse in the CTEK app: the charger balances
> against that.

**Setup, options and troubleshooting: [ctek_njord_sim/DOCS.md](ctek_njord_sim/DOCS.md)**

## What it does

- **Reports the meter** to the charger from live per-phase current in Home
  Assistant, so the charger's built-in load balancing works without a
  Nanogrid Air.
- **Shows the whole picture**: house load and car draw per phase against your
  fuse, and the limit the charger itself settled on.
- **Tracks cost.** Per-session energy and cost, priced at the rate in force at
  the time, with a browsable session log.
- **Watches the link** to each charger, so a marginal Wi-Fi connection is
  visible rather than mysterious.

## Development

```bash
python -m venv .venv
./.venv/Scripts/pip install paho-mqtt aiohttp pytest
./.venv/Scripts/python -m pytest tests/ -q
```

`tools/` holds what was used to work the protocol out — a port scanner, a
traffic sniffer and an analyser. It also has a fake charger and a fake Home
Assistant, so the add-on can be run against nothing real:

```bash
python tools/mock_charger.py --port 18830 --self-balance
python tools/mock_hass.py --port 18123 --mqtt-port 18830
```

Run the add-on outside Home Assistant by pointing `CTEK_OPTIONS` at an options
JSON file and `CTEK_HASS_WS` at a Home Assistant WebSocket URL.

## Status

Working and in use. What remains is in [todo.md](todo.md).

## License

Copyright (C) 2026 Andreas Fridh. **AGPL-3.0-or-later** — see
[LICENSE](LICENSE).

Use, study, modify and share it freely. If you distribute a modified version,
or run one that other people interact with over a network, you must offer them
the source under the same license.

[PROTOCOL.md](PROTOCOL.md) records an interoperability finding about a
third-party product, taken from observed network traffic.
