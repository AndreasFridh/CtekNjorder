# Todo

## Done

- **Meter only (1.0.0)** — the add-on reports the meter and the charger does
  its own load balancing, as with a real Nanogrid Air. No setpoints are sent.
- **Electricity price input** — per-session energy and cost, cost per hour per
  charger, and the totals on the dashboard. Cost accumulates as it goes, so a
  price change mid-session is priced correctly. The unit is read from the
  entity, so öre and cents are handled as well as whole units.
- **Link monitoring** — round-trip time and loss to each charger, with a
  sparkline on its card. A TCP connect to the MQTT port rather than ICMP.
- **Charger cards** — draw per phase, the charger's own limit, state, session
  energy and cost, power, lifetime energy and link quality.

## Open

### Characterise meter silence

If the meter data stops (the add-on stops reporting on a stale reading, or
crashes), what does the charger do, and how fast? Observed: it falls back to
6 A when it has never received meter data. With a car charging, stop the
add-on and watch the charger over a few minutes.

### Fill in the `State` enum

Observed: 0 (no car), 2 (charging), 3 (plugged in, waiting), 4 (paused by the
car), 8 (plugged in after a long pause). Finished and fault are unknown.

### Several chargers

Each charger balances alone against the same meter reading, so two chargers
do not share the fuse between them. Worth confirming how the CTEK app handles
several chargers behind one Nanogrid Air.

### Smaller things

- Cost history beyond the current session — daily and monthly totals.
- Solar: `activePowerOut` is reported when an export sensor is configured;
  whether the charger uses it is unknown.