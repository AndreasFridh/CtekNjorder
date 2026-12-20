# CTEK Njord GO ↔ Nanogrid Air — MQTT protocol

Reverse-engineered from live captures on 2026-08-21 (a 60 s and a 15 min run).
Not documented by CTEK; derived entirely from observed traffic.

## Participants

| Role | Serial | Firmware | Notes |
|---|---|---|---|
| Charger (Njord GO) | `40000A00X0000001` | `r3.2.2-0-g673feded_mmiR1` | **Runs the MQTT broker** on `192.168.1.50:1883` |
| Nanogrid Air | `40000B00Y0000002` | `ngair.1.3.2-0-g388a64c` | Meter gateway + load-balancing controller — **this is what we replace** |
| Meter | — | — | `meterType: "P1"`, `vendor: "KAM"` (Kamstrup, via P1/HAN) |

The charger is the broker. **Authentication is not enforced**: anonymous
connect, subscribe *and* publish all succeed (verified with `tools/test_write.py`).
Supplying `ctek` / a password also works, so the broker appears to ignore
credentials entirely. Plain MQTT 3.1.1, no TLS.

Throughout, `CB` = charger serial, `NGA` = adapter serial, `1` = outlet index.

## Topic map

### Published by the CHARGER (we subscribe)

**`ctek/ng-v2/client/{CB}/configuration`** — retained, static
```json
{"FW": "r3.2.2-0-g673feded_mmiR1", "StationPhaseRotation": "RST"}
```

**`ctek/ng-v2/client/{CB}/1/configuration`** — retained, static
```json
{"FuseRating": 16, "MinAllowedCurrent": 6, "PhaseConnected": [true,true,true], "PrimaryPhase": 1}
```
The charger's own limits. `FuseRating` 16 A is the charger's ceiling;
`MinAllowedCurrent` 6 A is the EV standard floor — below this a car must stop
rather than charge slower.

**`ctek/ng-v2/client/{CB}/1/update`** — every **1.0 s**
```json
{"State": 2, "EvUsesPhase": [1,1,1], "MaxAllowedCurrent": 16, "Current": [16.0,16.0,16.0]}
```
`Current` is the EV's actual per-phase draw. `MaxAllowedCurrent` echoes the
setpoint the charger is currently honouring — use it to confirm our commands
land. `State: 2` = charging (the only value seen; the car never unplugged).

**`ctek/ng-v2/client/{CB}/1/info`** — every **10 s**
```json
{"energy": 7824262, "power": 10130}
```
`energy` in Wh (lifetime, monotonic), `power` in W.

**`ctek/ng-v2/debug`** — retained, every **6.0 s**
```json
{"ids": "40000A00X0000001,", "status": [2,0,9,64]}
```
Confirmed charger-published: it kept a metronomic 6 s cadence straight through
an adapter restart. `ids` is a comma-terminated list of known charger serials.
`status[0]` matched the preceding outlet `State` in all 163 comparable samples
across the three local captures (all were `2`, so other values are not verified
here). `status[1]` was always `0` in these captures. `status[2..3]` vary
(`9,64` → `255,63` → `79,82`); all three fields remain unidentified and are
not used for control or plug detection.

### Published by the NANOGRID AIR (we must reproduce)

Meter data goes out on **two parallel topic trees** with identical payloads,
about 1 s apart (median 1.18 s in the long capture). The `sma` tree ("smart
meter adapter") is addressed to the charger; the `nga` tree is keyed by the
adapter's own serial. In a December 2026 live trace, the add-on sent the
copies back-to-back, followed in several cycles by a `0` within 100 ms with
no matching add-on pause request. The timing suggests a meter-triggered
response but does not identify the publisher. The add-on now spaces the
copies without delaying the primary reading or any current command.
On 0.30.2 the stops persisted: multiple unmatched `0` messages arrived
5–131 ms after `sma/meterdata`, **before** the delayed `nga` copy, even with
all reported phases at or below 9.3 A. The maintainer confirmed no physical
Nanogrid Air was installed. This rules out back-to-back copies as a necessary
trigger and makes charger-local handling the leading hypothesis, but the
broker exposed no client-count topic or publisher identity.
The maintainer identified these stops as the charger's own legacy balancing.
Since 0.31.0 the add-on re-sends its allowance over a lower foreign command,
but only while that allowance is positive and the meter data is valid.

Field capture under 0.31.0 (2026-12-19): with the counter active, the
remaining stops were the add-on's own. The car ramped to its 7-11 A offer
within a few seconds; the next Home Assistant report (about 5 s after the
ramp) already contained it on all three phases, while the 10 s lag
assumption placed the ramp after the sample. The ramp was counted as house
load, room fell below 6 A and the add-on paused - every time the car reached
its allowance. The meter's lag is therefore not fixed at 10 s; it varies
within a report period. Field capture under 0.34.2 (2026-12-20): with Nanogrid Air enabled in the
CTEK app, the charger's own balancer answered a meter reading of
11.7/19.9/12.9 A - which included its own car at 11.3 A - with `0`, and
**obeyed it within about a second**: the car dropped from 11.3 to 8.2 A and
then to 0.3 A, before our counter (sent 5 s later) arrived. It does not
subtract its own car from the meter data. Repeated stops ended in State 8 and
an error in the CTEK app. Since 0.35.0 a charger we let charge is fed the
house load (meter minus every car) instead of the raw reading.

Since 0.31.1 a rise shared by every loaded phase,
up to what the car drew in that window, may keep an existing offer.

**`ctek/client/{CB}/sma/adapterinfo`** and **`ctek/nga/{CB}/adapterinfo`** — retained
```json
{"serialno": "40000B00Y0000002", "fwVersion": "ngair.1.3.2-0-g388a64c", "vendor": "CTEK"}
```
Note the asymmetry: `adapterinfo` uses the **charger's** serial on both trees,
while `meterinfo`/`meterdata` use the **adapter's** serial on the `nga` tree.
It reads as an announcement: "adapter X is now serving charger Y".

**`ctek/client/{CB}/sma/meterinfo`** and **`ctek/nga/{NGA}/meterinfo`** — retained
```json
{"meterId": "", "meterType": "P1", "vendor": "KAM"}
```

**`ctek/client/{CB}/sma/interval`** and **`ctek/nga/{NGA}/interval`** — on announce
```
10
```
Bare integer. The meter-data cadence in seconds, and it matches the observed
10 s `meterdata` period. Published only as part of the announcement sequence.

**`ctek/client/{CB}/sma/meterdata`** and **`ctek/nga/{NGA}/meterdata`** — every **10 s**
```json
{"activePowerIn": 13.8, "activePowerOut": 0.0, "current": [20.0,20.0,20.0], "voltage": [230.0,230.0,230.0]}
```
Whole-house totals at the grid connection point, **including** the car.
Values in the examples throughout are round illustrative figures, not readings
lifted from a capture; the field names, units and types are what was observed.
Power in **kW** — note the charger's own `info.power` is in **W**.
`activePowerOut` is export (solar); it stayed `0.0` throughout.

> **The charger publishes here too (field log, 2026-09-24).** With no
> Nanogrid Air on the network, a setpoint the add-on did not send arrived on
> this topic **0.1–0.3 s after every meterdata message the add-on
> published** (every 10 s): `6` for the first minute, then `16`, the same
> cold-start shape attributed to the adapter below. The charger appears to
> run its own load balancing on the meter data it is fed, publish the result
> here, and obey **whichever setpoint arrived last**. MQTT cannot say who
> published a message, so in the original captures some of the "adapter"
> setpoints may have been the charger's. Consequences seen: a `0` pause
> overridden within seconds (the car restarted every cycle), and a steady `7`
> overridden to `16` for a few seconds every ten. Since 0.20.0 the add-on
> immediately re-sends its own setpoint whenever a higher foreign one arrives.
> A December 2026 raw capture showed non-retained `0` on the same control
> topic immediately after our `10`, and again after meterdata with no phase
> above 9.3 A. The add-on still offered positive current. The sender and
> reason for those stops were not identifiable; do not assume they are safe
> to override.
> In a December 2026 live observation, states 2 and 3 still alternated while
> a positive 6–10 A offer was maintained, with brief draw below 1 A. A
> separate stop followed a meter update while the car was drawing about
> 6 A. State transitions alone do not identify which side stopped charging.
> **Confirmed in the field (2026-09-24):** with that in place the start-stop
> cycling stopped. A charger overridden for ~0.1-0.3 s does not act on it.
>
> **Still cycling while charging is blocked (reported 0.21.0).** Every
> override is itself a `0`, and each `0` restarts the pause. Since 0.21.1 a
> blocked charger is fed an overloaded meter reading (100 A per phase) so its
> own balancing is expected to answer `0` too. In a field log from 2026-12-11,
> the add-on requested `0` once. For the next ~25 minutes it observed only
> foreign `0` setpoints, about 15 s apart, with no reassertions or logged
> state changes. The initial report showed a 16 A limit but 0.0 A draw.
> This is consistent with a stable pause; the log does not identify the
> foreign publisher or record every instantaneous current sample.

**`ctek/ng-v2/controller/{CB}/1/current`** — every **12–15 s** ← **the control channel**
```
16
```
A bare integer, **not JSON**: the load-balancing setpoint in amps. This single
topic is the entire control surface. It is a **heartbeat** — republished on
cadence whether or not the value changed (65 messages in 15 min).

## Observed adapter startup sequence

At t≈438 s in the long capture the Nanogrid Air restarted, giving us its
cold-start behaviour for free:

```
t=438.1  nga/{CB}/adapterinfo        ─┐
t=438.2  nga/{NGA}/meterinfo          │ re-announce
t=438.5  client/{CB}/sma/meterinfo    │
t=439.9  client/{CB}/sma/adapterinfo ─┘
t=446.0  controller/{CB}/1/current  6   ← commands the SAFE MINIMUM first
t=446.4  client/{CB}/sma/meterdata      ← first meter reading
t=448.2  client/{CB}/sma/interval  10
t=456.6  client/{CB}/sma/meterdata      ← second reading
t=465.9  client/{CB}/sma/meterdata      ← third reading
t=471.7  controller/{CB}/1/current  16  ← jumps straight to full, ~26 s later
```

Two behaviours worth copying:

1. **Start at `MinAllowedCurrent`, not at the computed maximum.** The adapter
   commands 6 A before it has any meter data, and only then raises.
2. **Raise after roughly 25–30 s** (about three meter readings), and raise in
   **one step** to the computed value rather than ramping gradually.

Throughout this window the house baseline never exceeded 5.5 A, confirming the
6 A was a cold start, **not** an overload response.

## Load-balancing model

House baseline (everything except the car) is derived, not measured:

```
baseline[p] = meter.current[p] - charger.Current[p]
allowed[p]  = main_fuse - baseline[p] - safety_margin
setpoint    = clamp(min(allowed over phases the EV uses), 0, min(FuseRating, user_max))
```

So a meter reading `[20.0, 20.0, 20.0]` with the car taking `[16.0, 16.0, 16.0]`
leaves a house baseline of `[4.0, 4.0, 4.0]` A.

`setpoint` must then snap to the legal set: **0, or 6–16 A**. There is no valid
value between 1 and 5 — below `MinAllowedCurrent` the only option is to pause.

**This describes the balancing, not who does it.** Field tests on
2026-12-20 settled that the **charger itself** runs this model on the meter
data it receives, and obeys its own result within about a second:

- Fed the raw meter reading (house *and* car, as a Nanogrid Air sends it)
  with no setpoints from us, the charger settled on its own limit - 12 A,
  then 11 A with ~5 A of house load on a 16 A fuse - and charged steadily at
  ~11.2 A on all three phases.
- Every earlier attempt to command the current fought that balancing: our
  setpoint and the charger's own alternated on the control topic, the car
  cycled between `State` 2, 3 and 4, and after a few minutes it went to
  `State` 8 and the CTEK app reported an error.
- Feeding a reading with the car subtracted (0.35.0) made the charger balance
  against a house that did not exist; the charger does its own subtraction.

So from 1.0.0 the add-on is only the meter: it reports the reading as
measured and never publishes on `controller/.../current`. The main fuse the
charger balances against is the one set in the CTEK app. The snapping rule
above is the charger's own.

### Phase rotation

`StationPhaseRotation: "RST"` is straight-through (charger L1→meter L1, etc.).
Other values would mean the charger's phases are cross-wired relative to the
meter, and comparing `meter.current[p]` to `charger.Current[p]` directly would
then throttle against the wrong phase. `PrimaryPhase: 1` and
`EvUsesPhase: [1,1,1]` identify which phases the EV actually loads.

## Resolved

- **Auth** — not required for read or write.
- **Cold start** — command 6 A, gather ~3 meter readings, then jump to target.
- **Control cadence** — heartbeat every 12–15 s, not only on change.
- **`debug` publisher** — the charger.

## Still open

1. **Failsafe on controller silence.** If `controller/.../current` stops, does
   the charger hold the last setpoint, decay to `MinAllowedCurrent`, or stop?
   Not yet observed — the adapter never went silent for long enough. Until this
   is known, treat our add-on crashing as *unsafe* and keep the watchdog.
2. **Is `0` accepted** to pause charging, and are non-integers accepted?
   Only `6` and `16` have been observed in a capture. Field report
   (2026-09, add-on 0.17.1): with `0` re-published every 15 s the car was
   heard starting and stopping repeatedly, drawing ~0.7 A in bursts. Suspected
   cause: each repeated `0` restarts the charger's pause.

   The 0.17.2 logs contradicted that. `MaxAllowedCurrent` read **16
   throughout**, while we commanded 0 and while we commanded 6, and each pause
   (`State` 4) held only ~2 s after our command before charging resumed. That
   fits a **second controller** - a Nanogrid Air still on the network -
   sending 16 on the same 12-15 s heartbeat, overriding each of our commands
   two seconds later. The add-on now subscribes to its own control topic and
   reports any setpoint it did not send. Whether a lone `0` holds is still
   unconfirmed.

   Unplugging the Nanogrid Air did **not** stop it, so that was not the
   cause. What the logs show is every `0` being followed by `State` 3 → 4 →
   (~2 s) → 2, i.e. **each `0` starts a fresh pause sequence**, and
   `MaxAllowedCurrent` never shows the `0` (nor a commanded `6`). Since 0.19.0
   a `0` is sent once and repeated only if the car draws ≥ 2.5 A through it.
   Still open: does a lone `0` hold, or does the charger resume charging
   after it?

   Related field observation (0.19.0, charging allowed): with a steady
   setpoint of 7 the car sat at ~7 A but spiked to 13-16 A for a few seconds
   roughly every 25-30 s, the meter rising with it. So non-zero setpoints do
   not hold steadily either. Needed to explain it: a `tools/sniff.py` capture
   showing our `controller/.../current` messages against the charger's 1 Hz
   `update` around a spike.

   Field log, 2026-09-24 (0.19.0, Nanogrid Air unplugged, charging blocked):
   a **`16` appears on `controller/{CB}/1/current` that the add-on did not
   send**, and every time the charger goes `State` 4 → 2 (resumes) 1-3 s
   later. Cycle ≈ 20 s: our `0` → `State` 3 for 6-12 s → foreign `16` →
   `State` 4 → `State` 2, car waking at ~0.5 A. The source is unknown:
   either the charger publishes its default to the control topic as it
   resets after a `0`, or another client on the broker does. 0.19.2 logs
   each one with its delay after our last command to tell them apart.

   Resolved by the 0.19.3 log: the foreign setpoints arrive every 10.0 s, in
   step with our meterdata, not with our commands. See the note under the
   control topic above.
3. **`State` enum.** Field report (2026-09, add-on 0.17.2, car plugged in)
   saw five values. States 3 and 4 use the maintainer's December 2026
   interpretation; other labels reflect the observations below:

   | `State` | Seen when |
   |---|---|
   | `1` | Mock charger only - not yet seen on hardware |
   | `2` | Charging; also ~0.5 A while a car wakes and starts |
   | `3` | Plugged in, waiting for the charger or charging |
   | `4` | Plugged in, paused by the car |
   | `8` | On connect, car plugged in, nothing drawn - after a long pause |

   The sequence `2 → 3 → 4 → 2` repeated every ~15 s while two controllers
   were fighting (see below). A December 2026 field log also shows repeated
   foreign 6 A offers while the add-on held 0 A, with `4 → 2 → 3` and brief
   0.4–0.6 A wake-ups. The log does not identify the source of the offers,
   the reason for the 0 A allocation, or a physical unplug state. The maintainer
   identifies 6 A as the charger's built-in minimum fallback on loss of
   controller contact. The snippet does not timestamp link loss or establish
   the fallback timeout. The three local MQTT captures contain only `State: 2`
   and no explicit plug flag on the outlet update; `status[0]` repeats the state.
4. **Does the charger require `adapterinfo`** before honouring a setpoint, or is
   the control topic sufficient alone?
5. **No overload event captured.** The house baseline never exceeded 5.5 A, so
   real throttling behaviour against a main fuse is still untested.
