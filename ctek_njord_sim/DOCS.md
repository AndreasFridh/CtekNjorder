# CtekNjorder

Replaces the CTEK Nanogrid Air. The add-on connects to the charger's own MQTT
broker, impersonates the adapter, and commands a charging current based on
real-time per-phase readings from Home Assistant.

## Before you start

**Only one controller may be running at a time.** The charger accepts a
setpoint from whoever publishes one, so if the original adapter is still on the
network the two will disagree and the charging current will flap between them.

Unplug it, or block it at your router — most routers can deny a device network
access in one click, and it is reversible. Either way the adapter needs no
reset and recovers on its own if you put it back.

You do **not** need to unpair, factory-reset, or reconfigure the charger
itself.

## The web UI

Open it with **Open Web UI** on the add-on page. To keep it one click away,
turn on **Show in sidebar** there too — it then appears as *Njord*.

Everything is configurable from the UI; you never need the Configuration tab.

- **Dashboard** — the allowed current and why; the main fuse, max charge
  current and safety margin as editable boxes that apply immediately; a
  per-phase bar showing house load and car draw against your fuse; a chart of
  the meter's three phases; a chart of allowed versus actually drawn current;
  and charger state.

  Charts cover 5 minutes to 7 days and are kept across restarts in `/data`
  (about 500 KB for the full week). The last 30 minutes are held at one sample
  per second; anything longer is shown as per-minute peaks, so a brief spike
  still appears rather than being averaged out.
- **Settings** — every option, grouped, with an entity picker that lists your
  own sensors. Limits and behaviour take effect immediately, so you can tune
  the fuse or the margin while a car is charging. Connection and entity changes
  are flagged as needing a restart, and there is a button for that.

## Several chargers

Add up to six, each with its own address - each charger hosts its own MQTT
broker, so there is nothing shared to point at. Leave a row's address blank to
ignore it; blank rows are not chargers and their toggle stays greyed out.

Only chargers that actually answer take part. One that is switched off,
unplugged, or that you simply do not own is left out of the split entirely, and
its share goes to the cars that are there. Anything not answering is retried
every 15 seconds, so a charger that comes back - or is switched on for the
first time - joins on its own without restarting the add-on.

A charger that has never answered is reported separately from one that was
working and dropped off, because the first usually just means an address for a
charger that does not exist.

The meter sees every car at once, so there is one allowance for the whole
property, and it is divided between the cars that want it.

**Sharing** decides how:

- **optimal** (default) notices when a car is not taking everything it was
  offered - because of its own onboard limit, or because it is tapering near
  full - and hands the surplus to a car that can use it.
- **even** always splits equally. More predictable, but it leaves current idle
  whenever one car cannot use its share.

A charger with no car plugged in is never given a share of contested current,
so it cannot strand current a waiting car could use. That is worked out from
behaviour - a charger offered current that does not take it - because only the
charging value of the charger's `State` field has ever been confirmed against
real hardware.

When there is surplus left over after every car that is asking has been served,
an empty charger keeps a minimum standing offer instead of being switched off,
so a car plugged in later starts at once rather than waiting for the next
check.

When there is not enough for everyone, fewer cars charge properly rather than
all of them being pushed below the 6 A floor where a car must stop anyway. Cars
already charging keep priority, so the choice does not flip back and forth.

## Setup

### 1. Find your chargers

The charger hosts the MQTT broker itself. Its address is shown in the CTEK app
under the charger's network details, as `mqtt://<ip>` with a port (normally
1883). Put that IP in the **Chargers** table on the Settings tab, one row per
charger.

No username or password is needed — the broker accepts anonymous connections.
The credential fields exist only in case a future firmware locks that down.

Leave `charger_serial` empty and the add-on will discover it from the broker's
retained topics on connect. Check the log for `Bound to charger ...` to confirm.

### 2. Set your main fuse

**Main fuse** is the rating of your property's **main** breaker, per phase — not
the charger's fuse, and not the breaker on the charging circuit. Get this
right; everything else depends on it.

If you are unsure, choose the smaller value. Understating the fuse makes the
car charge more slowly than it could, which is harmless. Overstating it can
trip your main breaker.

### 3. Point it at your meter

**Current sensors** takes exactly three entities, one per phase, reporting
**amps** at your grid connection point. A P1/HAN meter reader is ideal, since
that is the same source the Nanogrid Air uses.

The picker lists your own sensors filtered to amps, so you can choose rather
than type. They will look something like:

```
sensor.p1_meter_current_phase_1
sensor.p1_meter_current_phase_2
sensor.p1_meter_current_phase_3
```

These must measure the **whole property**, including the charger. The
balancing works by keeping this reading under your fuse, so a circuit that
excludes the car leaves the car's own draw invisible and your spare capacity
over-estimated.

`voltage_entities`, `power_in_entity` and `power_out_entity` are optional and
only affect the meter data mirrored back to the charger, not the balancing.

### 4. Watch it in dry run

**Meter only (beta)** under Behaviour is off by default and requires an add-on restart.
Enable exactly one charger and configure the three current sensors. Voltage (all three)
and import/export power in W or kW are optional; without them 230 V and power derived
from current are sent. Disable Dry run to transmit. The add-on forwards measured
values (including charging load) in the normal wire units, never writes a current setpoint,
and stops forwarding if measurements are stale. Set the main fuse and charging limit in
CTEK; the add-on limits, scheduling, and sharing do not apply in this mode.

`dry_run` starts **on**. The add-on connects, reads everything, and shows the
setpoint it *would* send without sending it. A banner on the dashboard says so.

Let it run through a charging session and watch the dashboard: `house` should
track your meter, `car` should track the charger, and the per-phase bars should
sit sensibly below your fuse line.

When you are satisfied, turn **Dry run** off on the Settings tab. It takes
effect immediately, with no restart — the log will say
`Dry run DISABLED - now controlling the charger`.

## Charging only when you want it

**Charge enable** takes an entity Home Assistant switches on and off. While it
is off every charger is held at 0 A; when it comes back on, load balancing
resumes. Point it at an `input_boolean` driven by whatever price automation you
already run.

Leave it blank and charging is always permitted.

If the entity is set but reports `unavailable`, `unknown`, or anything the
add-on does not recognise, **charging is permitted**. This gate exists to save
money, not to keep anyone safe, and a sensor dropping out overnight must not
quietly leave a car uncharged. Only an explicit off stops charging.

The gate can only ever withhold current. It never raises an allowance, and load
balancing still applies underneath it, so enabled does not mean unlimited.

While the gate is off, the dashboard says **Charging not allowed due to high
price** in red on each charger card, and the charging chart shades those spans
red.

The picker offers `input_boolean`, `switch` and `binary_sensor` entities, but
you can type any entity id: a numeric sensor works too, where `0` means off.

### Charging Active Due to Low Price

The add-on publishes `binary_sensor.ctek_njorder_charging_low_price` back to
Home Assistant. It is **on** while a car is actually drawing current *and* the
charge-enable entity is explicitly on. A gate that is unavailable still lets
the car charge, but does not turn this on — that charging is not happening
because power is cheap. It is always off when no charge-enable entity is set.

Its attributes carry the gate entity, the gate's state and whether a car is
charging. The entity is re-posted every minute, so it reappears shortly after
Home Assistant restarts.

### Power and energy

For each charger the add-on also publishes, named after the charger
(`Garage` → `garage`):

| Entity | Unit | What |
|---|---|---|
| `sensor.ctek_njorder_garage_power` | W | Charging power right now, from the charger itself |
| `sensor.ctek_njorder_garage_energy` | kWh | The charger's lifetime energy counter |

The energy sensor is `total_increasing` with device class `energy`, so it can
be added to the **Energy dashboard** as an individual device. Both come from
the charger every 10 s and read `unavailable` while it is offline.

Like the low-price entity these are posted by the add-on rather than created
by an integration: they cannot be renamed in the UI, and after a Home
Assistant restart they take up to a minute to reappear.

## What charging costs

**Electricity price** takes an entity carrying the current price per kWh. With
it set, each charger's card shows the energy and cost of the session in
progress and what it is costing per hour, and the dashboard totals both.

The unit is read from the entity, so a sensor publishing öre or cents is
handled as well as one publishing whole currency units. **Currency** is the
label shown beside the figures and is cosmetic.

Cost accumulates as energy is used, at the price in force at the time. On an
hourly tariff the price changes during a session, and costing the total at the
final price would be wrong for every session that spans a change.

Energy comes from the charger's own lifetime meter, so it is the charger's
measurement rather than an estimate.

## Raw MQTT topics

Enable **Raw MQTT monitor** under **Settings → Configuration → Behaviour**,
restart the add-on, then open **Settings → Raw MQTT topics**. Select a charger
and filter by topic. **Latest by topic** groups the latest messages in an
expandable topic tree. Open a topic to see its JSON fields and original text.
Expanded branches stay open during live updates. **Recent changes** shows
payload changes newest first. The outlet update and `ctek/ng-v2/debug` show
observed state labels where available; unidentified status bytes remain raw.
To investigate physical plug detection, compare `/update` and `/debug` before
and after unplugging and reconnecting the car. The Dashboard charger card shows the same state label and raw code under
**Charger state**. These labels do not drive session tracking or charging.

The read-only monitor reuses the charger?s existing MQTT connection and
subscribes to `#` and `$SYS/#` on that connection. If the broker denies the
wildcard, it shows the normal control subscriptions instead. It can only see
messages the broker exposes,
including retained messages when available. It does not publish, scan other
hosts or access internal charger state. It keeps up to 256 topics and 120
changes per charger in memory, previews up to 4 KiB per payload, and shows
non-UTF-8 previews as base64. No raw payloads are written to disk. Topic names
and payloads may contain private device identifiers; disable the monitor when
finished and redact them before sharing.

## Charging sessions

The **Sessions** tab lists every completed charging session and keeps them
across restarts: which charger, the day, start and end times, how long it ran,
how long it actually charged, energy, cost, the average price paid, and the
peak current drawn.

Sessions are inferred from MQTT current draw, not from charge permission or a
Home Assistant plug sensor. Pauses can split a session: the charger?s MQTT
status has no verified physical unplug indicator yet. Existing records are kept.

Elapsed time and charging time are listed separately on purpose. Load balancing
pauses a car through a household peak, so a session can run for hours while
charging for far less, and a single "duration" would hide that.

Totals are shown for the last 7 days, the last 30, and all time. The average
price is cost divided by energy rather than a mean of prices, which is what
tells you whether charging at cheap hours is actually working.

Costs only appear if an electricity price entity is configured; energy and
timings are recorded either way.

## Link quality

Each charger's card shows the round-trip time to it and how many checks got no
answer, with a small graph of recent measurements. A charger on marginal Wi-Fi
turns into something visible rather than charging behaviour that seems
inexplicable.

This is a TCP connect to the charger's MQTT port, not an ICMP ping. ICMP would
need a privilege the add-on does not have, and the TCP handshake tests the path
charging actually depends on — a charger can answer pings while its broker is
unreachable.

## How it decides

Once per meter report (about every 10 s), nothing in between:

1. Read the meter current on L1-L3.
2. Read what each charger is drawing and what it is allowed.
3. House load per phase = meter − charger draw.
4. Room = main fuse − margin − busiest phase's house load.
5. Go up or down from the current offer:
   - **Down:** straight to the room, at once; 0 A only below the 6 A minimum.
   - **Up:** start at 6 A, then at most **+2 A per report**, so each step is
     seen in the next reading before the following one.

Only the charge-enable switch or a meter problem changes the offer between
reports.

```
other_load = max(0, meter_current - EV_current_at_meter_sample)
EV_budget  = max(0, main_fuse - safety_margin - other_load)
```

The CTEK charger is symmetric: one setpoint applies to all three phases, so
6 A allowed is 6 A on L1, L2 and L3. The offer is therefore limited by the
busiest phase, even for a car that only charges on one. With a 16 A main
fuse, zero margin and 9 A of other load on the busiest phase, the room is
7 A: the charger is offered 6 A, then 7 A at the next meter report.

When the load rises, the offer steps down to what the house leaves - it is
paused at 0 A only when that is below the charger's 6 A minimum. **Load per
phase** shows the same allowance on every phase: the car's draw, plus the
part of the allowance it is not using. With multiple chargers, the allocator
shares each phase's budget without spending it twice.

- The EV reading comes from charger history at or before the estimated meter
  sample time (`max(10, meter_lag)` seconds before the report). The delay is
  used to match readings, not to hold a decision. To increase the budget on a
  phase, the controller credits only the lowest EV draw over one reporting
  interval ending at the estimated sample. This prevents a recent ramp from
  being subtracted from a reading that may predate it. A phase that reports
  above the limit cannot get a budget increase. Cuts still use the aligned
  estimate immediately. Missing or stale telemetry gets no EV credit.
- Offers are rounded down and capped by the charger's own fuse rating and
  configured maximum. If the budget does not reach its legal minimum, the
  charger gets 0 A. The charge-enable switch can also force 0 A.
- Missing, invalid or unconfirmed meter data commands 0 A. A valid unchanged
  phase value can be confirmed by Home Assistant without advancing its meter
  timestamp. Once that timestamp is too old, no EV draw is credited for that
  phase. This distinguishes an unreadable entity from a quiet one, but cannot
  detect an integration that continues to return a frozen numeric value. A change the meter has
  not reported cannot be detected yet. Keep a suitable safety margin and set
  **Meter lag floor** higher if the readings arrive more than 10 seconds late.
- **Total allowed** is the command, not proof the car is drawing current.

## Options

| Option | Default | What it does |
|---|---|---|
| `charger_host` | — | The charger's IP. It *is* the MQTT broker. |
| `charger_port` | `1883` | Plain MQTT, no TLS. |
| `charger_username` / `charger_password` | empty | Not needed; the broker is anonymous. |
| `charger_serial` | empty | Auto-discovered when blank. |
| `adapter_serial` | empty | The serial we announce as. Any stable string works. |
| `main_fuse` | `25` | **Your main breaker, per phase.** The hard ceiling. |
| `max_charge_current` | `16` | Your own cap. The charger's own 16 A rating also applies. |
| `safety_margin` | `1.0` | Amps held back from the fuse. |
| `phase_rotation` | `RST` | Overridden by the charger's own setting. |
| `current_entities` | — | **Required.** Three entity IDs, amps, one per phase. |
| `voltage_entities` | — | Optional. Defaults to 230 V per phase. |
| `power_in_entity` / `power_out_entity` | — | Optional. Derived if unset. |
| `stale_timeout` | `30` | Seconds without a report or confirmation of a valid unchanged value before charging pauses. |
| `meter_lag` | `0` | Estimated measurement delay in seconds. Values 0–10 use 10 s; increase for slower feeds. |
| `control_interval` | `15` | Setpoint heartbeat, seconds. |
| `meter_interval` | `10` | Meter data cadence, seconds. |
| `charge_enable_entity` | — | Optional. An `input_boolean`, `switch` or `binary_sensor`; charging is permitted while it is on. Blank, unavailable or unrecognised all mean permitted. |
| `price_entity` | — | Optional. Price per kWh; unit read from the entity. |
| `currency` | `SEK` | Label shown beside costs. Cosmetic. |
| `ping_interval` | `30` | Seconds between link checks. |
| `dry_run` | `true` | Log decisions without sending them. |
| `log_level` | `info` | Use `debug` for per-tick detail. |

## Troubleshooting

**Other MQTT command** on a charger card shows a recent lower setpoint seen on
its control topic. It is not an acknowledgment, and MQTT does not identify the
sender. While the add-on's own allowance is positive and its meter data is
valid, it re-sends that allowance over a lower command, at most every 2 s.
This counters the charger's built-in balancing. If the meter data becomes
invalid, charging is disallowed, or the allowance drops below the charger
minimum, the add-on stops countering and sends 0 A itself. The two meter topic copies are sent about one
second apart, as in the original adapter captures.

Open **Settings → Live charger log** to investigate an unexpected wake-up. Compare
the UTC timestamps of the observed foreign setpoint, any request to reassert
0 A, and the charger's state and draw. The panel refreshes every two seconds
without debug logging. It keeps the last 200 events in memory, even with the
panel closed; restarting the add-on clears them.

**`Configuration error: current_entities must list exactly 3 entity_ids`**
You have fewer or more than three. Blank entries are stripped, so remove any
empty rows.

**`These entities are not present in Home Assistant: ...`**
The entity IDs are wrong. Check them in Developer Tools → States.

**Log shows `FALLBACK: house data NNs old` while the meter looks fine**
Fixed in 0.10.1. Home Assistant sends no event when a sensor re-reports an
unchanged value, and freshness used to be judged by the last event - so a
steady house looked like a dead meter. Update the add-on.

**Log shows `FALLBACK: no house data`**
The add-on connected to the charger but has no meter readings. Either the
entity IDs are wrong, or they report non-numeric states such as `unavailable`.

**No `Bound to charger ...` line**
It reached the broker but saw no retained configuration topic. Confirm the IP,
and that the charger is powered and on the same network.

**Charging keeps starting and stopping**
Check whether the available current crosses the charger's minimum. The add-on
commands 0 A below the minimum and resumes as soon as the meter shows enough
room. Before a resume command it sends real meter data immediately to replace
the artificial overload used during the pause. If changes do not line up with the meter, check **Meter lag floor** and
the charger phase mapping. The dashboard shows why a charger is paused.

## Limitations

The maintainer reports that the charger falls back to its minimum (typically
6 A) when it loses controller contact. The add-on counters a higher offer while
connected and restores a known 0 A pause immediately on reconnect. It cannot
override the charger while the MQTT link is down, and the timeout and ordering
on physical hardware have not been measured.

The MQTT `State` field distinguishes some charging and paused states, but no
physical unplug state has been verified. The Raw MQTT panel can help identify
which topic or state changes on unplug.
