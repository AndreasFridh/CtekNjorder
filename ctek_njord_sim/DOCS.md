# CtekNjorder

Replaces the CTEK Nanogrid Air. Like the original adapter, the add-on is the
charger's **meter**: it reads your house's per-phase current from Home
Assistant and reports it to the charger every few seconds. The charger does
the load balancing itself, against the main fuse you set in the CTEK app.

The add-on never sends a charging current. Earlier versions tried to steer the
charger directly, and every attempt fought its built-in balancing: the car
started and stopped until the CTEK app showed an error. Fed the real meter
reading, the charger charges steadily and backs off on its own when the house
needs the current.

## Before you start

**Only one meter may report to a charger.** If a real Nanogrid Air is still on
the network, the charger receives two sets of meter data. Unplug the adapter or
block it at your router. It needs no reset and recovers on its own if you put
it back.

**Set your main fuse in the CTEK app**, and the same value as **Main fuse**
here. The charger balances against the CTEK value; the add-on uses its own to
pause charging (below) and to draw the fuse line on the charts.

You do **not** need to unpair, factory-reset, or reconfigure the charger
otherwise.

## The web UI

Open it with **Open Web UI** on the add-on page. To keep it one click away,
turn on **Show in sidebar** there too.

- **Dashboard**
  - **Car drawing**, **Charger limit** and **House (busiest phase)** at the
    top. The charger limit is the current the charger's own balancing settled
    on; the house figure is the meter minus the car.
  - **Load per phase**: house load and car draw against your main fuse, per
    phase, and the values last reported to the charger.
  - A chart of the meter's three phases, and one of the charger's limit
    against what the car actually drew.
  - One card per charger: draw per phase, state, session energy and cost,
    power, the charger's own limits and the link to it.

  Charts cover 5 minutes to 7 days and are kept across restarts in `/data`.
  The last 30 minutes are held at one sample per second; anything longer is
  shown as per-minute peaks, so a brief spike still appears.
- **Sessions**: every charging session with energy, cost and timings.
- **Settings**: every option, with an entity picker listing your own sensors,
  the live activity log and the raw MQTT monitor.

The meter lags the charger by a few seconds, so while a car ramps up or down
the house/car split is briefly approximate. The meter total is always the
measured value.

## Several chargers

Add up to six, each with its own address: each charger hosts its own MQTT
broker. Leave a row's address blank to ignore it. The same meter reading is
reported to every charger. Each charger balances on its own, so two chargers
do not share the fuse between them - set their limits in the CTEK app
accordingly.

Anything not answering is retried every 15 seconds, so a charger that comes
back joins on its own.

## Setup

### 1. Find your chargers

The charger hosts the MQTT broker itself. Its address is shown in the CTEK app
under the charger's network details, as `mqtt://<ip>` with a port (normally
1883). Put that IP in the **Chargers** table on the Settings tab.

No username or password is needed. The serial is discovered from the broker's
retained topics; the log says `bound to charger ...` once it is.

### 2. Point it at your meter

**Current sensors** takes exactly three entities, one per phase, reporting
**amps** at your grid connection point. A P1/HAN meter reader is ideal, since
that is the same source the Nanogrid Air uses. They must measure the **whole
property, including the charger** - the charger expects to see its own car in
the reading, exactly as the real adapter reports it.

**Voltage sensors** and **Import/Export power** are optional. Without them the
add-on reports 230 V and power derived from current.

### 3. Turn off dry run

`dry_run` starts **on**: the add-on connects and shows everything, but reports
nothing to the charger. Check that the dashboard's meter matches your meter,
then turn **Dry run** off on the Settings tab. It applies immediately.

## Charging only when you want it

**Charge enable** takes an entity Home Assistant switches on and off, such as
an `input_boolean` driven by your price automation. While it is **off**, the
add-on reports every phase at the **Main fuse** current (a real reading above
it is never lowered), so the charger sees no spare capacity and pauses the car
itself. When it turns back on, the real meter is reported at once and the
charger resumes.

No setpoint is sent either way - the charger's own balancing does the pausing.
Leave the entity blank and charging is always allowed; `unavailable`,
`unknown` or anything unrecognised also mean allowed, so a dropped sensor
cannot leave a car uncharged overnight. While it is off the dashboard shows a
red banner and the charging chart shades those spans.

Set **Main fuse** to at least the value in the CTEK app: reported below it,
the charger would still see spare capacity and keep charging.

## If the meter stops

If a phase has neither reported nor been confirmed by Home Assistant for
**Stale timeout** seconds, the add-on stops reporting and says so in a red
banner. The charger then falls back to its own safe behaviour rather than
balancing against a reading that is no longer true. Reporting resumes as soon
as the readings return. While **Charge enable** is off the full-fuse reading is
still sent, since it can only make the charger back off.

Home Assistant sends no event when a sensor re-reports an unchanged value, so
the add-on asks it every 10 seconds to confirm a quiet value is still current.
A steady house is not mistaken for a dead meter.

## Power and energy in Home Assistant

For each charger the add-on publishes, named after the charger
(`Garage` -> `garage`):

| Entity | Unit | What |
|---|---|---|
| `sensor.ctek_njorder_garage_power` | W | Charging power right now, from the charger itself |
| `sensor.ctek_njorder_garage_energy` | kWh | The charger's lifetime energy counter |

The energy sensor is `total_increasing` with device class `energy`, so it can
be added to the **Energy dashboard** as an individual device. Both read
`unavailable` while the charger is offline, and take up to a minute to
reappear after Home Assistant restarts.

## What charging costs

**Electricity price** takes an entity carrying the current price per kWh. With
it set, each charger's card shows the energy and cost of the session in
progress and what it is costing per hour. The unit is read from the entity, so
öre or cents are handled as well as whole units. **Currency** is the label.

Cost accumulates as energy is used, at the price in force at the time, from
the charger's own energy meter.

## Charging sessions

The **Sessions** tab lists every completed charging session and keeps them
across restarts: which charger, the day, start and end, how long it ran, how
long it actually charged, energy, cost, the average price paid, and the peak
current drawn.

A session is one plug-in. It starts when the charger reports a car connected
and ends when the cable is unplugged (the charger reports no car for over a
minute), or when the car has stopped drawing for 30 minutes while still
plugged in - it has finished. Pauses in between, from the charger's own
balancing or the car, stay part of the same session: **Charging** shows how
long it actually drew current.

Sessions recorded before 1.2.0 were split at every pause; fragments less than
30 minutes apart are rejoined once, on the first start after updating.

## Raw MQTT topics

Enable **Raw MQTT monitor** under **Settings → Configuration → Behaviour**,
restart the add-on, then open **Settings → Raw MQTT topics**. It reuses the
charger connection, subscribes to `#` and `$SYS/#`, and shows the latest
message per topic as a tree, or recent changes. Nothing is written to disk.
Topic names and payloads contain device serials; disable the monitor when
finished and redact them before sharing.

## Link quality

Each charger's card shows the round-trip time to it and how many checks got no
answer. This is a TCP connect to the charger's MQTT port, which tests the path
the meter data actually uses.

## Options

| Option | Default | What it does |
|---|---|---|
| `chargers` | — | Name, address and port of each charger. |
| `charger_username` / `charger_password` | empty | Not needed; the broker is anonymous. |
| `adapter_serial` | empty | The serial we announce as. Any stable string works. |
| `current_entities` | — | **Required.** Three entity IDs, amps, one per phase. |
| `main_fuse` | `25` | Your main breaker per phase, the same as in the CTEK app. Reported on every phase while Charge enable is off. |
| `charge_enable_entity` | — | Optional. While off, the charger is made to pause. Blank or unavailable means allowed. |
| `voltage_entities` | — | Optional. Defaults to 230 V per phase. |
| `power_in_entity` / `power_out_entity` | — | Optional. Derived from current if unset. |
| `price_entity` | — | Optional. Price per kWh; unit read from the entity. |
| `currency` | `SEK` | Label shown beside costs. |
| `stale_timeout` | `30` | Seconds without a report or confirmation before reporting stops. |
| `meter_interval` | `10` | How often meter data is reported to the charger, seconds. |
| `ping_interval` | `30` | Seconds between link checks. |
| `raw_mqtt` | `false` | Raw MQTT monitor. |
| `dry_run` | `true` | Connect and show everything, but report nothing. |
| `log_level` | `info` | Use `debug` for more detail. |

Options from 0.x that steered the charger - `max_charge_current`,
`safety_margin`, `allocation_strategy`, `meter_lag`, `control_interval`,
`phase_rotation` and `meter_only_beta` - are no longer used. Saved values are accepted and ignored.

## Troubleshooting

**The car stops when the house is busy.** That is the charger balancing: it
pauses below its 6 A minimum when the house leaves less than that under the
main fuse set in the CTEK app. The dashboard's **Charger limit** shows 0 A.

**Charger limit stays at 6 A.** The charger is not receiving meter data. Check
that **Dry run** is off, that no red meter banner is shown, and that the
current sensors report numbers.

**`Configuration error: current_entities must list exactly 3 entity_ids`**
Fewer or more than three are set.

**No `bound to charger ...` line in the log**
It reached the broker but saw no retained configuration topic. Confirm the IP,
and that the charger is powered and on the same network.

**Settings → Live charger log** lists every change in charger state, every
change in the charger's own limit, and meter outages, with UTC timestamps.

## Limitations

The charger's own load balancing is a black box: the add-on reports the meter
and shows what the charger decided, but cannot see its rules. No physical
unplug state has been verified in the MQTT `State` field.