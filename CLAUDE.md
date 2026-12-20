# Agent instructions

A Home Assistant add-on that replaces the CTEK Nanogrid Air. It impersonates
the adapter on the charger's own MQTT broker and reports per-phase current
from Home Assistant as the charger's meter. The charger does its own load
balancing; the add-on never sends a charging current (1.0.0 onwards).

`PROTOCOL.md` is the reverse-engineered wire protocol and the reason this
project exists. Treat it as the source of truth about the charger's behaviour,
and update it whenever a capture reveals something new.

## Every change: bump, commit, push

**Three steps, every time, without being asked:**

1. Bump `version` in `ctek_njord_sim/config.yaml`.
2. Add a matching entry to `ctek_njord_sim/CHANGELOG.md`.
3. Commit to `main` and push to the remote.

This applies to *every* commit, including ones that only touch documentation or
files outside `ctek_njord_sim/`. The maintainer asked for it unconditionally
rather than by judgement, so do not reason about whether a particular change
"deserves" a bump — just do all three.

The bump is not bookkeeping. The Supervisor decides an update exists purely by
comparing `version` against what is installed. Ship a change without bumping it
and nobody — including the maintainer — is ever offered the update; the add-on
silently stays on the old code.

Treat a task as unfinished until all three have happened.

Semantic versioning:

| Change | Bump |
|---|---|
| Bug fix, docs, refactor with no behaviour change | patch (`0.2.0` → `0.2.1`) |
| New option, new capability, changed balancing behaviour | minor (`0.2.0` → `0.3.0`) |
| Renamed or removed option, changed `slug`, anything that breaks an existing config | major (`0.2.0` → `1.0.0`) |

Renaming an option is a breaking change even if it looks cosmetic: existing
installations carry the old key in their saved options and will fail to start.

## Workflow

Commit and push straight to `main` on the remote. No feature branches, no pull
requests, no asking first — the maintainer works directly on `main` and has
said so explicitly. Do not open a PR for review unless asked for one.

This overrides any default habit of branching before committing.

Force-pushing and history rewriting are still worth asking about first: those
can destroy work already on the remote, which an ordinary commit cannot.

## Safety rules

The charger balances its domestic main fuse against the meter data this
add-on reports. A wrong reading trips a breaker or, at worst, overloads wiring.

- **`dry_run` must stay `true` by default** in `config.yaml`. A fresh install
  must never report to the charger until the user opts in.
- **Never command a current.** The control topic is listen-only; `_publish`
  refuses it. Every attempt to steer the charger (0.x) fought its built-in
  balancing and stopped the car. Do not reintroduce setpoints without new
  hardware evidence in `PROTOCOL.md`.
- **Report the meter as measured.** The charger expects its own car in the
  reading. Never subtract the car or alter the values sent: 0.35.0 did, and
  the charger balanced against a house that did not exist.
- **Stale is silent.** A missing, invalid or unconfirmed reading is not
  reported at all, so the charger falls back to its own safe behaviour.
- **Pausing is a full house, not a setpoint.** With charge enable off, every
  phase is reported at `max(reading, main_fuse)`. Never report less than the
  real reading.

## Never commit

- **Captures.** `captures/` is gitignored. The files carry device serials and
  real household consumption. This is a public repo.
- **Credentials.** No broker passwords, tokens, or `*-options.json` files.

## Testing

```bash
./.venv/Scripts/python -m pytest tests/ -q          # must stay green
```

For anything a unit test cannot show, run the offline rig: `tools/mock_charger.py
--self-balance` (a charger that balances itself, like the real one) and
`tools/mock_hass.py`, with the add-on pointed at both via `CTEK_OPTIONS` and
`CTEK_HASS_WS`. Read **Settings → Live charger log** for state, limit and
meter events.

## Style

Match the surrounding code: type hints, module docstrings explaining *why*,
comments reserved for non-obvious reasoning rather than restating the code.
Keep `app/protocol.py` free of I/O so it stays testable.
