# Teleop GUI

Drive the robot's mallet by hand over USB serial, and log what the ESP32 reports.
First step toward the Kalman filter: every command sent and every state line
received is written to a CSV with timestamps from both the PC and the ESP32.

**Status:** written and tested against the built-in fake device only
(`tests/`, plus a headless run of the GUI). Not yet run against a real ESP32.

## Setup (Windows, PowerShell, from `src/teleop`)

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

## Run

```powershell
.venv\Scripts\python teleop.py --fake          # no hardware
.venv\Scripts\python teleop.py --list          # show serial ports
.venv\Scripts\python teleop.py --port COM5     # real ESP32
.venv\Scripts\python teleop.py                 # pick a port in the window
.venv\Scripts\python -m unittest discover -s tests
```

## Controls

| Input | What it sends |
|---|---|
| WASD or arrows | Velocity at the current speed setting (`+`/`-` changes it, 10% steps of the firmware's `vmax`) |
| Hold left mouse | If homed: the mallet chases the mouse like the sim's mouse control. If not homed: a joystick, the drag distance from where you clicked sets the velocity. |
| Release mouse / keys | `V` with zero velocity (the firmware ramps down) |
| **Space** | **STOP**: sends `S` every tick and ignores input until you press Enter |
| H | "The mallet is at the home dot now": sends `Z` with the home position (table centre, 10% of the length from the robot's wall). Place the mallet there by hand first. This turns on the soft travel limits. |
| C | Clear a latched e-stop (only works once the e-stop input is closed again) |
| Esc | Sends `S` three times and quits |

Commands go out at 50 Hz all the time, zeros included, so the firmware watchdog
(150 ms) only fires if the GUI, the PC or the cable stops.

On screen: the yellow arrow is what you are sending, the white arrow is the
measured velocity, the thin rectangle is the soft travel area from the firmware.
The readout shows each stage the command goes through: **sent** (GUI), **target**
(after speed and travel limits), **ramped** (after the acceleration limit),
**actual** (encoders).

## Logs

`logs/teleop_<date>_<time>.csv` (ignored by git). Columns: `kind` (`tx`, `rx`
or `msg`), `pc_time` (`time.perf_counter()`, seconds), then the command or the
state fields from `docs/serial-protocol.md`. Use `--log path.csv` or `--no-log`.

## Files

- `teleop.py`: the Pygame window, input, sending, logging.
- `protocol.py`: message formatting and parsing (shared with anything else that
  talks to the ESP32).
- `fake_device.py`: a pretend ESP32 with a Python copy of the firmware's limiter
  and a simple lagging gantry model. Keep its limiter in step with
  `src/firmware/teleop_esp32/include/motion_limiter.h`.
