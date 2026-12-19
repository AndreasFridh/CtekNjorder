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

```
error   = (main_fuse - safety_margin) - house_current      (per phase)

raising:   allowed = allowed + error / 2      gradual, and damped
shedding:  allowed = car_current + error      immediate, and exact

setpoint = the lowest allowance across the phases the car uses
```

`house_current` is the meter reading exactly as it comes, cars included — the
car is deliberately *not* subtracted out of it. Subtracting gives an allowance
containing the previous allowance, which returns through the meter and sets the
next one: a loop with a gain of one, which oscillates by construction rather
than by mistake. Correcting the reading itself makes the response a choice.

The result is snapped to what the charger will accept: **0 A, or 6–16 A**.
There is no value between 1 and 5 A — below the 6 A floor an EV must stop
rather than charge slower, so the add-on commands 0 and pauses.

### Safety behaviour

- **Cold start.** Opens at 6 A and only raises once it has valid readings,
  matching what the real adapter does.
- **Sheds fast, restores slowly.** The controller checks for cuts every second,
  even during a hold. It cannot see a load change until the meter reports it.
  Raising still waits `raise_delay`; restarting also respects `restart_hold`.
- **Waits for feedback.** Before increasing an existing allocation, each phase
  the car uses must have a report estimated to cover the last allocation change.
  The add-on checks Home Assistant's `last_reported` in the background, even
  when phases are unchanged. It can recover missed updates, but it will not
  treat an old report as new just because Home Assistant responds. If an
  increase is on hold, the dashboard shows which phase or feed is blocking it.
  **Meter rate** measures report spacing, not the age of the reading.
- **Ignores its own wake.** For a few seconds after each change the car is
  still ramping and the meter still reports its previous draw. The add-on
  holds instead of throttling against that transient. Pausing is exempt, so a
  real overload is never delayed.
- **Offers the room that exists.** The allowance is capped at what the house
  could absorb — the car draw already inside the meter reading, plus whatever
  is left under the limit — so a car taking every amp offered still lands at or
  below the fuse. A quiet house therefore offers the charger's full rating, not
  a cautious fraction of it.
- **Compares like with like.** For each phase, look up the last charger sample
  at or before the report time minus `max(10, meter_lag)` seconds. Missing
  history gets no EV credit. The phase bars use this same estimate. **Total
  allowed** is the final allocation after holds, not proof of charging. Check
  the charger card for live draw. With a 16 A limit and 9.5 A of non-EV load,
  6.5 A is available: a 6 A minimum fits, but 7 A does not.
- **Never offers room that is not there.** A paused car is absent from the
  reading, so the reading sits under the limit however loaded the house is.
  What may be offered is capped by the room actually available, not just by the
  6 A a car needs to start — below that, the answer is to stay paused.
- **Falls back when blind.** If the current entities go stale or unavailable
  for longer than `stale_timeout`, it drops to `fallback_current` rather than
  guessing. A charger that stops reporting is treated the same way: it stops
  counting as a car that could give current back.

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
| `stale_timeout` | `30` | Seconds before readings count as stale. |
| `fallback_current` | `6` | Commanded when flying blind. |
| `raise_delay` | `30` | Seconds of sustained headroom before raising. |
| `settle_window` | `10` | Seconds after a change when the reading is untrusted. |
| `meter_lag` | `0` | Estimated measurement delay in seconds. Values 0–10 use 10 s; increase for slower feeds. |
| `restart_hold` | `90` | Seconds a paused car must wait before restarting. |
| `settle_tolerance` | `1.5` | Amps of command-vs-actual mismatch counted as "still ramping". |
| `control_interval` | `15` | Setpoint heartbeat, seconds. |
| `meter_interval` | `10` | Meter data cadence, seconds. |
| `charge_enable_entity` | — | Optional. An `input_boolean`, `switch` or `binary_sensor`; charging is permitted while it is on. Blank, unavailable or unrecognised all mean permitted. |
| `price_entity` | — | Optional. Price per kWh; unit read from the entity. |
| `currency` | `SEK` | Label shown beside costs. Cosmetic. |
| `ping_interval` | `30` | Seconds between link checks. |
| `dry_run` | `true` | Log decisions without sending them. |
| `log_level` | `info` | Use `debug` for per-tick detail. |

## Troubleshooting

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
Check **Meter rate** on the dashboard first. The add-on paces itself to that
figure automatically. If readings describe loads more than ten seconds in
the past, set **Meter lag floor** to the expected delay. **Restart hold**
separately limits how often a car may be started again after a pause; cars
fault after several quick cycles.

**The setpoint flaps between values**
Increase `settle_window` if your car ramps slowly, or `raise_delay` if the
household load itself is swinging.

## Limitations

The maintainer reports that the charger falls back to its minimum (typically
6 A) when it loses controller contact. The add-on counters a higher offer while
connected and restores a known 0 A pause immediately on reconnect. It cannot
override the charger while the MQTT link is down, and the timeout and ordering
on physical hardware have not been measured.

The MQTT `State` field distinguishes some charging and paused states, but no
physical unplug state has been verified. The Raw MQTT panel can help identify
which topic or state changes on unplug.
