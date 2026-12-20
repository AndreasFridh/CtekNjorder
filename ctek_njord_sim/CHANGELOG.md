# Changelog

## 1.2.0

- A charging session is now one plug-in: it starts when a car is connected and
  ends when the cable is unplugged or the car has stopped drawing for 30
  minutes. Pauses by the charger's balancing no longer split it into many
  short sessions. Without a charger state, sessions still follow the current.
- Existing sessions split that way (less than 30 minutes apart) are rejoined
  once on start-up.

## 1.1.0

- **Charge enable** is back. While the entity is off, every phase is reported
  to the charger at the **Main fuse** current, so its own balancing sees no
  spare capacity and pauses the car; when it turns on, the real meter is
  reported immediately. Still no setpoints are sent. Blank or unavailable
  means charging is allowed. A red banner and shaded chart spans show when it
  is off.
- **Main fuse** is used again rather than being for charts only. Set it to the
  same value as in the CTEK app.

## 1.0.0

The meter-only mode from 0.36 is now the only mode. Field tests showed the
charger balances its own load against the meter data it receives; every
attempt to steer it fought that balancing and stopped the car.

- The add-on is the charger's meter, like the Nanogrid Air: it reports the
  per-phase current from Home Assistant as measured, to every configured
  charger, and **never sends a charging current**. Set your main fuse in the
  CTEK app - that is what the charger balances against.
- If the meter goes missing, invalid or stale, nothing is reported and a red
  banner says so; the charger falls back to its own safe behaviour.
- New dashboard: **Car drawing**, the **Charger limit** the charger's own
  balancing chose, and the **House** load on the busiest phase; per-phase
  house and car against the main fuse; a chart of the charger's limit
  against the car's draw; and per-phase draw, state and limits on each
  charger card. The activity log records charger state, every change in the
  charger's limit, and meter outages.
- Removed options: `max_charge_current`, `safety_margin`,
  `allocation_strategy`, `charge_enable_entity`, `meter_lag`,
  `control_interval`, `phase_rotation` and `meter_only_beta`. Saved values
  are accepted and ignored. `main_fuse` now only draws the line on the charts.
- Removed the `Charging Active Due to Low Price` entity: the add-on can no
  longer hold charging for price. Power and energy entities are unchanged.

## 0.36.1

- Meter only (beta) now works with just the three current sensors. It
  required three voltage and two power sensors and, without them, sent the
  charger nothing - so the charger balanced blind and fell back to 6 A.
  Voltage defaults to 230 V and power is derived from current, as in normal
  mode; any voltage or power sensor that is configured must still be fresh.

## 0.36.0

- Added **Meter only (beta)**: forwards the meter readings to exactly one
  charger and never sends a current setpoint, leaving the load balancing to
  the charger itself.

## 0.35.0

- Fixed the charger stopping itself while charging. Its built-in balancer
  (active when Nanogrid Air is enabled in the CTEK app) counts its own car as
  house load: with L2 at 19.9 A, 11.3 A of it the car, it commanded 0 A and
  obeyed within a second. A charger we allow to charge now receives the house
  load - meter minus every car - in its meter data, so its own figure matches
  ours. A paused charger still receives the overloaded hold reading.
- Clearer activity log: every change of offer is one line with the reason and
  the numbers behind it (meter, house load, room, car draw); charger states
  are named; heartbeat repeats of the same setpoint are no longer listed.

## 0.34.2

- Fixed a steady charge being paused about a minute in. While the car charged
  at a constant 9.2 A, the meter values stopped changing; Home Assistant
  confirmed them but did not advance their timestamps, and the car's draw was
  then no longer subtracted. Its own 9.2 A counted as house load and the
  charger was sent 0 A. A confirmed, unchanged reading now credits the lowest
  draw the car held throughout since the reading was taken. Charger history is
  kept for 10 minutes to cover such quiet periods.

## 0.34.1

- An increase now waits until every phase has reported after the offer last
  changed, so the ramp cannot skip ahead on a partial update. Reductions are
  still applied the moment a reading calls for them.

## 0.34.0

- Simple ramp, one step per meter report: a charger starts at its 6 A
  minimum and rises at most 2 A per report, so every step is checked against
  the next reading before the following one. Reductions still go straight to
  what the house leaves, at once. Replaces the fixed hold after a start.

## 0.33.0

- The offer is decided once per meter report instead of every second.
  Between reports the house reading is unchanged, so recalculating only
  reacted to the car's own ramp and made the offer jump (for example
  11 → 7 → 11 A) within one 10 s period. The charge-enable switch and meter
  problems still act immediately.

## 0.32.0

- The charger is treated as symmetric: every allowance occupies all three
  phases, so the offer is always limited by the busiest phase, whichever
  phases the car reports using.
- A rising load steps the offer down to the current that is still free instead
  of pausing, including when the reading already contains the car's ramp. 0 A
  is sent only when less than the charger's minimum is left.
- **Load per phase** shows the allowance on all three phases: house, car draw,
  and the allowed but unused part.

## 0.31.1

- Fixed charging stopping exactly when the car reached its allowance. A
  meter report could already contain the car's ramp while the 10 s lag
  estimate placed it later, so the car's own draw was counted as house load
  and the offer dropped to 0 A. A rise shared by all loaded phases, up to what
  the car drew, is now credited to the car - only to keep an offer, never to
  raise one, and never when a phase reads over the limit.

## 0.31.0

- Counter the charger's built-in stop and lower commands with our own
  allowance, but only while it is positive and backed by fresh, valid meter
  data and the charge-enable gate. The window expires within 3 s if the
  control loop stops updating it. Our own pauses are unchanged and immediate.

## 0.30.3

- Documented live evidence of stop commands arriving after the primary meter
  message, before the second copy and without a physical Nanogrid Air.
  Charging behavior is unchanged.

## 0.30.2

- Match the original Nanogrid Air's spacing between the two meter topic
  copies. The charger-addressed copy still goes out immediately; a pause
  cancels any pending copy of the previous reading.

## 0.30.1

- Show a recent lower command from another MQTT publisher on the charger card.
  The allocation is our offer, not proof of the current the charger applies.

## 0.30.0

- When one charger starts or resumes, keep its first safe offer stable against
  increases for one meter feedback window. Cuts and pauses still apply at once.

## 0.29.0

- Prevent delayed meter readings from giving back amps based on a recent EV
  ramp. Budget increases credit only EV draw present across the sample window;
  reductions still use the aligned estimate immediately.

## 0.28.4

- Send real meter data before the first positive charging command after a pause,
  so the artificial overload used during the pause is cleared immediately.

## 0.28.3

- Removed unused ramp and restart-hold code after the switch to direct
  per-phase balancing. The meter cadence display, saved-option compatibility,
  and the Nanogrid Air capture replay model are unchanged.

## 0.28.2

- Fixed settings saves failing after the obsolete fallback current setting was
  removed. The dashboard reports HTTP errors instead of trying to parse plain
  text error responses as JSON.

## 0.28.1

- Keep unchanged phase values usable when Home Assistant confirms them, without
  rewriting their measurement timestamps or subtracting old EV draw.

## 0.28.0

- Compute each phase's EV budget directly from the fuse limit minus other
  load (meter current minus time-aligned EV draw). Apply it on the next tick
  without a ramp, raise delay, dwell or restart hold.
- Pause immediately when meter data is stale, missing or invalid. Legacy
  timing and fallback options remain accepted for existing installations but
  no longer affect charging.

## 0.27.3

- Recover missed meter updates from Home Assistant using report timestamps.
  Refresh phases concurrently and identify the phase or unavailable feed that
  is holding up a charging increase.

## 0.27.2

- Dashboard charger cards show the MQTT state description alongside its numeric
  code, using the same labels as Raw MQTT.

## 0.27.1

- Updated the MQTT labels for State 3 (plugged in, waiting for the charger or
  charging) and State 4 (plugged in, paused by the car). No control or session
  tracking changes.

## 0.27.0

- Repeated identical foreign setpoints and overrides no longer flood the live
  charger log. Setpoint reassertion timing is unchanged.
- Raw MQTT now shows a live topic tree, expandable JSON and original payloads,
  with an evidence-based view of outlet State and charger debug messages.

## 0.26.0

- Raw MQTT diagnostics use the existing charger connection instead of opening
  a second client. If wildcard access is denied, show the normal subscriptions.
- Removed the Home Assistant plug sensor from settings and session tracking.
  Existing saved options and session records remain readable.

## 0.25.0

- Added an opt-in, read-only Raw MQTT panel to Settings. Inspect the latest
  broker payload per topic or recent payload changes for each charger.

## 0.24.1

- Restore a known 0 A pause immediately on MQTT reconnect, before announcing
  the adapter. Mirror a hold reading for any paused charger, not only during
  a price block, to avoid the charger's own balancing undoing the pause.

## 0.24.0

- Recognize room for the minimum offer between regulator steps, without
  bypassing the raise, restart, meter-feedback or price checks.
- Show estimated headroom from the latest readings and the reason for a hold.
  Long-range charts show both the minimum and maximum offer per minute and
  record live charger draw rather than meter-aligned historical draw.
- An optional per-charger Home Assistant plug sensor counts one session from
  plug-in to unplug, including pauses and plug-ins that never draw current.

## 0.23.0

- Match each phase to charger history at least 10 seconds before its meter
  report. Wait for post-change feedback before increasing an allocation.
- Offer the charger minimum when it fits, including at 6.5 A spare, and
  apply even one-amp cuts without waiting for dwell.
- Show the final allocation, restart and feedback holds, and distinguish
  an offer from reported charging current on the dashboard.

## 0.22.1

- Documented a field observation of a price block with no repeated pause
  requests from the add-on. No change to charging behavior.

## 0.22.0

- Settings now shows a live charger log: charge-enable changes, current requests,
  foreign setpoints, pause retries, and reported charger state and draw.

## 0.21.1

- **A blocked charger now stays quiet instead of cycling.** While charging was
  not allowed, the charger answered each 10 s meter reading with its own
  setpoint (6 or 16 A); we countered with 0, and every 0 restarted its pause
  (State 3, 4, then 2 with the car waking) - the car starting and stopping
  every ten seconds. While charging is blocked the charger is now fed a meter
  reading that looks overloaded, so its own balancing also answers 0 and there
  is nothing to fight. Overstating load can only reduce current; real readings
  resume the moment charging is allowed. Unconfirmed on hardware: if the
  cycling persists, send the `debug` log.

## 0.21.0

- **Charging power and energy in Home Assistant.** For each charger, named
  after it: `sensor.ctek_njorder_<name>_power` (W) and
  `sensor.ctek_njorder_<name>_energy` (kWh, the charger's lifetime counter).
  The energy sensor is `total_increasing` / `energy`, so it can go straight
  into the Energy dashboard. Both come from the charger's own report every
  10 s, and read `unavailable` while it is offline.
- Entities are re-posted only when their value changes, plus once a minute so
  they survive a Home Assistant restart.

## 0.20.3

- **A car waking up is no longer recorded as a charging session.** While the
  charger kept a car paused, the car would briefly hold ~0.5 A, and each blip
  was booked as a "0.00 kWh, 0 min" session - cluttering the Sessions tab. A
  session is now only kept if the car took at least 0.02 kWh or reached 6 A,
  the legal minimum for real charging, so a genuine session is never lost
  even without an energy counter. Blips already in the log are dropped once,
  at startup.
- "Charging session started" is logged at debug; the end of a real session,
  with its energy and cost, is still logged at info.

## 0.20.2

- Removed the red "Something else is commanding" banner and its recurring log
  warning. The foreign setpoints turned out to be the charger's own load
  balancing, which is expected and has been countered since 0.20.0, so the
  banner only raised alarm over nothing. What does matter - the car actually
  drawing more than it is allowed - still has its own banner, "not holding
  its setpoint".
- A change in the charger's own setpoint is still logged at info.

## 0.20.1

- No functional change. `PROTOCOL.md` records that 0.20.0 stopped the
  start-stop cycling on real hardware: the charger does not act on its own
  setpoint when it is overridden within a fraction of a second.

## 0.20.0

- **Found and countered the cause of the start-stop cycling and the 16 A
  spikes.** The 0.19.3 log showed the "foreign" setpoints arriving every 10.0
  s, 0.1-0.3 s after each meter-data message this add-on sends: 6 A at first,
  16 A after a minute. The charger runs its own load balancing on the meter
  data we feed it, publishes the result on the same control topic, and obeys
  whichever setpoint arrived last. So every ten seconds it overrode us:
  - a 0 A pause became 6 or 16 A, and the car restarted - the cycling while
    charging was not allowed;
  - a 7 A allowance became 16 A for a few seconds - the spikes in the chart.

  Whenever a setpoint we did not send asks for **more** than ours, the add-on
  now re-sends its own at once, so the override lasts a fraction of a second
  instead of until the next heartbeat. A lower one is left alone: less
  current is always the safe direction.
- Repeated foreign setpoints are logged at debug; a change of value at info.
- `tools/mock_charger.py --self-balance` reproduces the charger's behaviour.

## 0.19.3

- No change to the add-on. New `tools/find_nanogrid.py`, run from a computer on
  the home network: sweeps the given subnets and flags anything that
  identifies itself as CTEK / Nanogrid (hostname, web page, `ctek-ng-air.local`)
  and every MQTT broker. With `--charger` it then prints every setpoint the
  charger receives, with timestamps, to line foreign ones up against devices
  being unplugged.

## 0.19.2

Diagnostics for the charger resuming by itself while charging is not allowed.

- The logs from 0.19.1 show a **16 A setpoint arriving on the control topic
  that this add-on did not send**, with the Nanogrid Air unplugged, and the
  charger resuming 1-3 s later every time. Either the charger publishes it
  itself as it resets, or something else on its broker does. Their timing
  tells the two apart, so every foreign setpoint is now logged (it was one a
  minute) with how long after our own last command it arrived.
- Each change of our own setpoint is logged at info.
- If the charger's broker publishes `$SYS/broker/clients/connected`, the count
  is logged - more clients than expected means another controller.
- The warning and banner no longer insist it is the Nanogrid Air.

## 0.19.1

- **Fixed: the allowance could get stuck low for good.** A car that took only
  part of its offer for 20 s - typically while ramping up slowly after a pause
  - was judged to be limited to what it drew, and capped there. The cap only
  lifted when the car took everything it was offered, but the offer was held
  under the cap, so it never lifted: a field chart showed 7 A allowed for
  twenty minutes with ~10 A of room. A car seen drawing more than its cap now
  clears it.
- **Warns when a charger does not hold its setpoint.** The same chart showed
  the car, allowed 7 A, spiking to 13-16 A every half minute, with the meter
  following it towards the fuse. The add-on now logs a warning and shows a red
  banner when a car draws more than 2 A over its setpoint for 2 s, judged only
  once the setpoint has been steady for 6 s, since a car may take up to 5 s to
  follow a cut.

## 0.19.0

- **A pause is sent once, not every 15 s.** With the Nanogrid Air unplugged
  the car still started and stopped over and over while charging was not
  allowed. The logs show why: every 0 A the add-on sent was followed by the
  charger going through State 3, then 4 (paused), then - two seconds later -
  back to 2 with the car waking. The heartbeat repeated the 0 every 15 s, so
  the cycle repeated every 15 s. 0.17.2 meant to stop repeating a confirmed
  pause, but this charger never confirms one: `MaxAllowedCurrent` stays at
  16. A pause now goes out once, and again only if the car is seen drawing
  real current (2.5 A or more) through it, which is also a faster reaction
  than the old 15 s heartbeat. A current the car is using is still refreshed
  on every heartbeat.
- A warning is logged whenever a car draws current through a pause - the
  evidence that the charger does not hold a lone 0.
- `tools/mock_charger.py --pause-lapses SECONDS` simulates a charger whose
  pause lapses back to full current, to exercise that path offline.

## 0.18.1

- No functional change. Fixed a test that failed about one run in twenty,
  whenever its samples happened to straddle a minute boundary.

## 0.18.0

- **Detects a second controller on the charger.** The logs from 0.17.2 showed
  the charger's `MaxAllowedCurrent` stuck at 16 A while we commanded 0 A, and
  every pause lasting about two seconds before charging resumed. That is
  another controller - almost certainly the Nanogrid Air, still plugged in -
  sending 16 A on its own heartbeat and overriding ours: the car starting and
  stopping over and over. The add-on now listens on its own control topic and,
  when it hears a setpoint it did not send, logs a warning and shows a red
  banner. The fix is to unplug or block the Nanogrid Air.
- The *Charging Active Due to Low Price* entity no longer flaps. It followed
  the car's instantaneous draw, which flickers across 0.5 A while a car
  starts; it now follows whether a car asking for current is being given any.
- `PROTOCOL.md` records the `State` values seen on real hardware (2, 3, 4, 8).

## 0.17.2

- **Fixed (probably): the car starting and stopping over and over while
  charging is not allowed.** The add-on held a steady 0 A, but re-sent that
  0 A every 15 s (the heartbeat) - and a charger that has already paused
  appears to go through its pause again each time, waking the car. A pause
  the charger has confirmed (`MaxAllowedCurrent` 0) is no longer re-sent. If
  the charger ever reports anything else, or stops reporting, 0 A goes out
  again on the next heartbeat. Current the car is actually using is refreshed
  exactly as before.
- Each charger's setpoint is now sent only when *its own* value changes, not
  whenever any charger's does.
- **New info-level log line** whenever a charger's reported `State`,
  `MaxAllowedCurrent`, or whether the car is drawing, changes. This is the
  evidence needed to confirm the fix and to learn what `State` values mean.

## 0.17.1

- **Fixed: a car being plugged in could go unnoticed.** A plug-in shows up as a
  change in the charger's `State`, and a change is only noticed once. The
  dashboard read the same state tracker as the control loop, so a dashboard
  refresh could get to the change first and leave the control loop thinking
  the charger was still empty. The car then waited for the next 5-minute
  re-offer, and the card said "Not connected". The dashboard now only reads
  the control loop's last verdict.
- **Fixed: the dashboard state call failed** until the regulator had taken its
  first step, i.e. until a charger was bound and the meter had reported.
- The idle card no longer says "Not connected". The add-on cannot see a plug,
  only current, so it now says "Not charging", or "No car drawing current"
  when it has concluded the charger is empty.
- Each card shows the charger's raw **Charger state** value. Only `2`
  (charging) is understood so far; please report what yours shows with a car
  plugged in but not charging.

## 0.17.0

- **Charging blocked by the charge-enable entity is now shown in red.**
  - The *Charging — allowed vs used* chart shades the spans where charging was
    refused on price, so a flat zero reads as a decision, not a fault.
  - Each charger card shows a red **Charging not allowed due to high price**
    tag, naming the entity that is off.
  - The dashboard banner says the same thing, in red.
- Chart history records the blocked flag, per second live and per minute
  (blocked if any second of it was) in the persisted history. History written
  by earlier versions loads as not blocked.

## 0.16.0

- **Charge enable now offers boolean entities.** The picker only ever listed
  numeric `sensor.*` entities with a power unit, so an `input_boolean`, `switch`
  or `binary_sensor` could not be chosen, even though the gate itself has always
  understood `on`/`off`. It now lists those, input_booleans first.
- **Electricity price has its own picker**, listing sensors whose unit is per
  kWh, instead of borrowing the power list.
- **New Home Assistant entity: `binary_sensor.ctek_njorder_charging_low_price`**
  ("Charging Active Due to Low Price"). On while a car is drawing current and
  the charge-enable entity is explicitly on. An unavailable gate still permits
  charging but does not turn it on. Re-posted every minute so it survives a
  Home Assistant restart.

## 0.15.3

- Moved the measured meter rate off the charger cards and onto the meter chart,
  where it belongs: there is one meter for the property, so on the cards it was
  simply repeated once per charger. The cards keep the charger's own rating and
  minimum, which really are per charger.

## 0.15.2

Diagnostics, after a report of charging still capped at 6 A on a free grid.

- **Each charger card now shows the charger's own fuse rating and minimum.**
  These come from its retained configuration and **override** the Max charge
  setting, so a charger reporting a low rating caps everything - and there was
  no way to see that. If Charger rating reads 6 A, that is the cap, not the
  balancing.
- **The measured meter rate is shown too.**
- Removed a dead `renderStats` function. Nothing had called it since the move
  to per-charger cards, so every diagnostic added to it - the meter cadence
  included - was being written to an element that does not exist.

## 0.15.1

- **The running version is shown in the web UI footer.** There was no way to
  tell from the outside which build was live, which makes "the behaviour does
  not match the changelog" impossible to diagnose - the answer is usually that
  the update has not landed. Check it against the version on the add-on page.

## 0.15.1

Version bump only — no code change from 0.15.0. Published so the Supervisor
offers the update to installations that did not pick up the previous release.

## 0.15.0

**Update if charging is capped at 6 A while the grid is free.** Reported from a
live install: a quiet house, nothing else drawing, and the charger still only
allowed the 6 A minimum.

- **The full available current is now offered.** An anti-windup rule held the
  allowance to roughly what the cars were already drawing, which with nothing
  drawing meant the 6 A floor - regardless of how much room there was. It was
  written before the rule beneath it, which caps the offer at what the house
  can actually absorb, and that one already guarantees the safety property: a
  car taking every amp offered still lands at or below the limit. The older
  rule only throttled charging, so it is gone.

- **A quiet house no longer freezes the allowance.** Home Assistant sends
  nothing when a value repeats, so a steady house looks the same as a dead
  feed. Steps were conditioned on the reading having *changed*, which stopped
  the allowance rising exactly when the house was quietest and there was most
  to give away - a charger sat at 10 A with 16 A free, indefinitely. Pacing is
  now purely a matter of elapsed time; a feed that has really died is still
  caught by `stale_timeout`.

- **The overload backstop no longer ratchets a car into a needless pause.** It
  took the overshoot off the current allowance every tick, so as the allowance
  fell and the lagging meter still showed the same overshoot, it came off
  again - walking a car with 10 A of room down to a stop in two ticks, and then
  restarting it. It now measures from what the cars were drawing when the
  reading was taken, the same anchor shedding uses.

- **A charger with no car is offered the current that exists**, rather than a
  token minimum, so a car plugged into a quiet house starts at full rate
  instead of climbing from 6 A. Where several are idle they share what is
  spare, and serve fewer chargers rather than putting every one below the 6 A
  floor.

## 0.14.0

**Update if the allowed current square-waves on a charger with no car.**

- **Our own commands are no longer mistaken for a car arriving.** Commanding
  0 A moves a charger into a suspended state and commanding 6 A moves it back,
  so our own decisions came back as `State` changes - which were read as "a car
  was probably just plugged in". An empty charger therefore toggled for ever:
  offered 6 A, judged idle two minutes later, paused; the pause changed
  `State`, that read as a car, and the offer returned once `restart_hold`
  expired. A `State` change is now only believed if it did not closely follow
  something we did.

- **A charger with no car is held steady at the minimum** rather than having
  its offer withdrawn, whenever there is surplus left after every car that is
  asking has been served. Withdrawing exists to free current for a waiting car;
  with none waiting it frees nothing, and it cost a visible square wave plus a
  five-minute probe cycle before a car plugged in later could start. A standing
  offer is never paid for out of contested current.

- **"Available capacity" on a charger card now reports what the house could
  spare**, not what is currently being offered. The allowance is deliberately
  held near what the cars actually draw, so the card read 6 A when the house
  had 16 A free.

## 0.13.2

Restored the maintainer name and contact address in `repository.yaml`.

## 0.13.1

No behaviour change.

- Cut the commentary in `app/regulator.py`, the 0.13.0 changelog entry and the
  docs down to what is actually load-bearing.
- Replaced the last device-specific serial and the verbatim meter readings in
  `PROTOCOL.md` with illustrative values.

## 0.13.0

**Update if the allowed current cycles up and down.** This replaces how the
charging current is worked out, and removes the tuning that used to be needed
to stop it swinging.

- **The car is no longer subtracted out of the meter reading.** That
  subtraction was the cause, not a detail of it: working out the house load as
  `meter - car` and allowing what is left puts the previous allowance back into
  the next one, delayed by however long the meter takes to report - a loop with
  a gain of one, which oscillates by construction. Earlier fixes gated that
  loop without changing its gain, which is why cycling returned on slower
  meters.

  The meter reading is now corrected directly. Raising moves half the distance,
  so it converges; shedding goes straight to the answer, because the safe
  direction is never slowed.

- **The meter's rate is measured, not configured**, and shown on the dashboard
  as **Meter rate**. Nothing is decided until a reading has arrived that
  postdates the last change. A ten-second floor applies: arrivals say how often
  a meter publishes, not how stale its value is, and some publish every two
  seconds while still describing the house ten seconds ago.

- **`meter_lag` now defaults to `0`, meaning automatic**, and acts as a floor
  on the measured rate rather than replacing it. Existing settings still work;
  most installations should set it back to 0.

- **A car can no longer ratchet its own allowance**, in either direction. The
  reading is now weighed against a car draw of matching age, taking the lowest
  recent draw when granting and the highest when cutting, so both err toward
  less current. Mixing a stale reading with a live draw let a ramping car climb
  to the ceiling unchecked, and a car winding down be walked to a needless
  pause.

- **A paused car is no longer offered room that is not there.** A car drawing
  nothing is absent from the meter reading, so the reading sits under the limit
  however loaded the house is. What may be offered is now capped by the room
  actually available, not just by the 6 A a car needs to start.

## 0.12.0

**Update if charging has been starting and stopping repeatedly.** Cars fault
after several quick stop-start cycles and then refuse to charge until they are
unplugged and plugged back in.

- **Fixed the cause.** The guard that stops the house baseline being re-derived
  while a car is mid-ramp skipped any charger allocated 0 A - which is the
  worst case there is. Winding a car down to zero leaves the meter holding its
  old draw while the charger reports almost none, so the subtraction credits
  the car's current to the house, the headroom collapses, and the filter holds
  that for its whole window. The car stops, the meter catches up, charging
  restarts, and round it goes.
- **New `meter_lag` setting (default 12 s).** A P1 meter reports every ten
  seconds or so, so a reading taken before the last change describes a world
  that no longer exists. The baseline is no longer re-derived until this long
  after a change. Raise it if cycling persists.
- **New `restart_hold` setting (default 90 s).** Pausing a car stays immediate,
  because that is what protects the fuse. Restarting now waits, because that is
  what protects the car. The two directions are no longer treated alike.
- **A backstop straight off the meter.** If the reading itself exceeds the
  limit, current is shed at once - no subtraction involved, so nothing for the
  timing to get wrong.

## 0.11.1

- No functional change. Cut the README from 239 lines to 90: setup, options and
  troubleshooting live in DOCS.md, which is what Home Assistant shows on the
  add-on page, and duplicating them was how they drifted apart.

## 0.11.0

- **Charging session log.** Every completed session is recorded and kept across
  restarts: charger, day, start and end time, how long it ran, how long it
  actually charged, energy, cost, average price paid, and peak current.
- **A Sessions tab** to browse them, with totals for 7 days, 30 days and all
  time, and a filter per charger.
- Elapsed time and charging time are shown separately, because load balancing
  pauses a car through a household peak - a session that ran ten minutes and
  charged for eight should say so rather than claim ten.
- Average price is cost divided by energy, not a mean of prices: a short
  expensive session and a long cheap one do not average to the middle.
- **Renamed to CtekNjorder** throughout the add-on and its documentation. The
  charger keeps its own name - it is still a CTEK Njord GO.

## 0.10.2

- **Fixed "waiting for capacity" with capacity plainly available.** A charger
  with no car takes none of the current it is offered, and that was recorded as
  a car limited to about 1 A. One amp is below the 6 A minimum a car can
  charge at, so it could never be served - and a paused charger cannot
  demonstrate demand, so nothing ever revisited it. Drawing nothing is now read
  as absence rather than as a limit, and no cap can fall below the minimum that
  can actually be commanded.
- **Draw now outranks `State`.** Current offered and not taken is measured;
  `State` has only ever been confirmed as "2 happens while charging". A charger
  reporting 2 with nothing plugged in used to hold an allocation indefinitely
  on the strength of a flag we cannot read.
- An empty charger is re-offered current every few minutes, and immediately
  whenever its `State` changes, so a car plugged in while it was paused is
  still noticed.
- **Clearer status.** A charger with no car now reads
  `ready - Not connected - Available capacity 16 A` instead of implying
  something is wrong.

## 0.10.1

Two fixes, both reported as "house data NNs old" while the meter was fine.

- **A steady house was mistaken for a dead meter.** Home Assistant does not
  send an event when a sensor re-reports the value it already had, so a house
  holding a constant load produces no events at all - and freshness was being
  judged by the last event. The best-behaved possible meter was the one most
  likely to be declared stale. Freshness now follows the connection and whether
  each entity holds a usable value, which is what actually determines whether
  our picture is current.
- **The fallback current never reached a charger.** Falling back reported a
  setpoint but no headroom, and the allocator divides headroom - so every
  charger got 0 A and `fallback_current` looked set while doing nothing.
- The dashboard now says "meter last changed" rather than "meter age", since a
  reading that has not changed in an hour is not necessarily an old one.

## 0.10.0

Everything that was on the todo list, plus a scrub of the repository.

- **Charge enable.** Point it at an entity your price automation switches and
  charging is held at 0 A while it is off. Unset, unavailable, or a state we do
  not recognise all mean permitted - this gate saves money, it does not keep
  anyone safe, and a dropped sensor must not silently leave a car uncharged.
  It can only withhold current, never raise an allowance.
- **Electricity price.** Each session is costed as it goes, at the price in
  force at the time, so an hourly tariff changing mid-session is priced
  correctly. Cards show session energy and cost, cost per hour, and the
  dashboard totals both. The unit is read from the entity, so ore and cents
  work as well as whole units. Energy comes from the charger's own meter.
- **Link monitoring.** Round-trip time and loss to each charger, with a
  sparkline on its card. A TCP connect to the MQTT port rather than ICMP: no
  extra privilege needed, and it tests the path charging actually uses.
- **Reworked charger cards.** One card each, with session, cost, power,
  lifetime energy, whether the car is limiting itself, and link quality.
- **No installation-specific details left in the repository.** Addresses and
  serial numbers are examples, no address ships as a default, and the setup
  steps no longer assume any particular router.

## 0.9.4

- No functional change. Records planned work in `todo.md`: a charge-enable
  input for price automation, an electricity price input for cost tracking,
  per-charger network monitoring, and a nicer set of charger cards.

## 0.9.3

- Added the add-on icon and logo, so it no longer shows a generic placeholder
  in the add-on store.

## 0.9.2

- **Fixed: a charger never recovered from losing its connection.** We connect
  with a clean session, so the broker forgets our subscriptions when the link
  drops - and the reconnect path skipped re-subscribing. The charger stayed
  silent afterwards while still counting as connected and still holding an
  allocation.
- **Only chargers that answer take part.** One that is switched off, unplugged,
  or simply does not exist is left out of the split entirely, and its current
  goes to the cars that are actually there.
- Anything not answering is retried every 15 seconds, so a charger that comes
  back - or is switched on for the first time - joins on its own.
- An unreachable charger is no longer reported as a failure. "Never reached"
  and "went offline" are shown differently, because the first usually means an
  address for a charger you do not have.
- Empty rows in the charger list no longer appear ticked. Showing them enabled
  made it look like six chargers were configured, and unticking one appeared to
  do nothing because a row with no address is ignored anyway.
- An offline charger shows "draw unknown" rather than its last reading.

## 0.9.1

- No functional change. Records the project's release habit: every change gets
  a version bump, a changelog entry, and a push to `main` — including
  documentation-only changes, so the add-on's version always moves when
  anything in the repository does.

## 0.9.0

**Up to six chargers.** The Nanogrid Air controls exactly one; this is the
reason the project exists.

- Each charger is configured with its own address, because each one hosts its
  own MQTT broker. Existing single-charger installs are migrated automatically
  and need no changes.
- The meter sees every car at once, so the house baseline is now the reading
  minus *all* of them, and the remaining headroom is shared out.
- **Sharing** setting: `optimal` notices a car that is not taking everything it
  was offered - an onboard limit, or tapering near full - and gives the surplus
  to a car that can use it. `even` always splits equally.
- A charger with no car is given nothing rather than a share, so it cannot
  strand current a waiting car could use. Demand is inferred from behaviour,
  because only the charging value of `State` has ever been confirmed on real
  hardware.
- When there is not enough for everyone, fewer cars charge properly rather than
  all of them charging illegally below the 6 A floor. Cars already charging
  keep priority, so the set does not churn.
- Per-charger cards on the dashboard: allocation, actual draw, and whether a
  car is capped, waiting, or absent.
- The UI is no longer cached, so it cannot be left stale against a newer API
  after an update.

## 0.8.0

- **Charts now survive a restart.** History is kept in two tiers: one sample a
  second for the last 30 minutes in memory, and one bucket a minute for the
  last 7 days written to `/data`. Each bucket keeps the worst value it saw, so
  a one-second spike is still visible a week later instead of being averaged
  away.
- Ranges extended to 5m / 30m / 6h / 24h / 7d.
- Straight after a restart the view falls back to the persisted buckets rather
  than showing an empty chart until the live tier refills.
- The charger serial gets its own full-width row instead of being squeezed
  into a narrow grid column.

About 500 KB on disk for a full week. Written append-only, roughly 60 bytes
once a minute, so it is not meaningful wear on an SD card.

## 0.7.1

- Licensed under AGPL-3.0-or-later. The web UI links to its own source, which
  is what the license requires of software people interact with over a network.

## 0.7.0

Closes the remaining items from the security and UX review.

- **The API now only answers the Ingress proxy.** Previously anything on the
  Supervisor's Docker network could change the charging limits or restart the
  add-on without authenticating. Mutating calls additionally require a header
  that a cross-origin form cannot set, so a malicious page cannot ride an
  Ingress session. `restrict_api` turns this off from the add-on's
  Configuration tab, which keeps working even if the check itself is what is
  stopping the UI loading.
- Settings warn before you switch tabs with unsaved changes.
- The allowed current is shown as the integer it is, not `6.0 A`.
- Banners announce themselves to screen readers.
- Added a favicon.

## 0.6.0

Security and UX review.

- **Fixed a stored XSS.** The charger serial is parsed out of an MQTT topic
  name, and the charger's broker accepts anonymous publishes from anywhere on
  the LAN — so the serial was attacker-controlled, and it was rendered into
  the dashboard unescaped. Serials are now validated before being adopted, and
  every value the page interpolates is escaped at the point of use.
- **Stopped serving the MQTT password back out.** `GET /api/settings` returned
  `charger_password` in cleartext. It now returns a placeholder, and posting
  the placeholder back leaves the stored secret alone.
- **The dashboard now says when it has lost contact with the add-on.** It used
  to freeze on the last reading, which looks identical to a healthy system —
  the worst failure mode for a page whose job is showing live current.
- **Stopped inventing charger state names.** Only `State: 2` has ever been
  observed, so the other labels were guesses shown as fact. Unknown states now
  display their number.
- Pinned aiohttp forward to 3.10.11.
- Added `SECURITY.md` and `tests/test_security.py`.

## 0.5.0

- **Safety fix.** When the charger's telemetry went stale the balancer assumed
  the car was still drawing its last setpoint and subtracted that from the
  meter reading. If the car was actually idle, the whole reading was house
  load and the subtraction invented headroom that did not exist: a 20 A house
  could be granted a further 16 A on a 25 A fuse. It now attributes none of
  the meter reading to the car once the charger goes quiet, which can only
  under-estimate spare capacity.

## 0.4.0

- Split the single chart in two. **Meter current** plots L1/L2/L3 separately
  against the fuse line, so you can read the actual Home Assistant sensor
  history rather than a collapsed peak. **Charging** plots allowed against
  actually drawn, so it is obvious whether the car is following its
  allowance or has tapered off on its own.
- Range selector: 5 / 15 / 30 minutes.
- Live values in the chart legends.
- Main fuse, max charge current and **safety margin** are now editable on the
  dashboard itself, with a line spelling out the arithmetic they feed:
  `25 A fuse - 1 A margin - 14.0 A busiest phase = 10.0 A available`.
  They apply to the running balancer as soon as they are changed.

## 0.3.0

- Web UI on Home Assistant Ingress, with a "Show in sidebar" toggle.
- Dashboard: allowed current and the reason for it, a per-phase bar showing
  house load plus car draw against the main fuse, a 30-minute history chart,
  and charger state.
- **Every option is editable in the UI.** Limits and behaviour apply to the
  running balancer immediately; connection and entity settings are flagged as
  needing a restart, with a restart button.
- Entity pickers list your Home Assistant sensors, filtered by unit, so the
  meter entities no longer have to be typed from memory.
- A configuration error no longer stops the add-on. It is reported in the UI
  and the balancer holds the safe fallback current, because exiting would
  leave the charger with no controller at all.

## 0.2.0

- Installable as a Home Assistant add-on repository: added `repository.yaml`,
  add-on documentation and this changelog.
- Pinned `WORKDIR /` in the Dockerfile so `python3 -m app.main` cannot break if
  the base image changes its default working directory.
- Pointed the add-on `url` at the real repository.

## 0.1.0

First release.

- Impersonates the CTEK Nanogrid Air on the charger's own MQTT broker.
- Load-balances against per-phase current from Home Assistant.
- Auto-discovers the charger serial from the broker's retained topics.
- Ships with `dry_run` enabled: decisions are logged, nothing is sent to the
  charger until you turn it off.
