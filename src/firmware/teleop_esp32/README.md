# Teleop firmware (ESP32)

Velocity control of the two gantry axes from serial commands, with speed,
acceleration and travel limits, a command watchdog, and a 100 Hz state report.
Protocol: `docs/serial-protocol.md`. All tunable numbers: `include/config.h`.

**Status:** written. Compiles with PlatformIO (platform `espressif32 @ 9.0.0`,
Arduino-ESP32 core 4.0.0, board `esp32dev`) with no warnings under `-Wall`. The
`#else` branch for the older 2.x core's PWM calls has not been compiled. The limiter is unit-tested on the PC. **Not run on an ESP32,
motors, drivers or encoders yet.** The encoder scale, motor feedforward, gantry
layout and switch positions in `config.h` are guesses until measured.

## Toolchain

PlatformIO, because it is a command-line build that works the same on Windows
and macOS and pins the ESP32 platform in `platformio.ini`.

```powershell
uv tool install platformio          # or: py -m pip install platformio
cd src/firmware/teleop_esp32
pio run                             # compile
pio run -t upload                   # flash (board on USB)
pio device monitor                  # 921600 baud, type P and Enter to see the info line
```

Limiter test on the PC (needs any g++):

```powershell
g++ -std=c++17 -Iinclude test/host/test_limiter.cpp -o test_limiter.exe; .\test_limiter.exe
```

## How the speed and acceleration limiting works

Every control tick (1 ms) `MotionLimiter::step` in `include/motion_limiter.h`
turns the last command from the PC into the velocity the motors should follow:

1. **Target.** Start from the commanded `(vx, vy)`. If the watchdog fired (no
   command for 150 ms), `S` was sent, or the e-stop latched, the target is `(0, 0)`.
2. **Speed limit.** If the target vector is longer than `MAX_SPEED`, scale it down
   so its length is `MAX_SPEED` (direction kept). Limiting the vector, not each
   axis, means a diagonal is not faster than a straight move. The simulator does
   the same in `apply_robot_velocity`.
3. **Travel limits** (only after homing with `Z`). To stop from speed `v` with
   deceleration `a` you need distance `d = v² / (2a)`. Turned around: with `d`
   metres left before a soft limit, the fastest you may still go toward it is
   `v = sqrt(2 · a · d)`. Each axis's target is capped at that, using
   `BRAKE_FRACTION · MAX_ACCEL` for `a` so braking starts a little early. Moving
   away from a limit is never capped. A pressed limit switch blocks its direction
   completely, homed or not.
4. **Acceleration limit (the ramp).** The motors follow a reference velocity
   `vref`, not the target. Each tick `vref` moves toward the target by at most
   `MAX_ACCEL · dt` (10 m/s² × 0.001 s = 0.01 m/s per tick), again as a vector,
   so sharp turns are limited too. A jump from 0 to 2 m/s therefore takes
   0.2 s, and the watchdog stop is a ramp down, not a slam.

Then `vref` becomes motor duty: `duty = v / V_AT_FULL_DUTY` (feedforward: how much
PWM that speed needs), plus an optional PI correction on the encoder speed
(`VEL_KP`, `VEL_KI`, both 0 at first), capped at `MAX_DUTY` (50% at first).

What the limits do **not** cover: the real mallet lags `vref`. With a 30 ms lag
in the fake device, the soft limit is overshot by 9 to 25 mm (0.5 to 2 m/s).
That is why `WALL_CLEARANCE` is 30 mm. Measure the real overshoot (drive slowly
into a soft limit, read `x`/`y` in the log) before trusting it at speed.

## Acceleration commands (`A`)

`A <seq> <ax> <ay>` treats the two numbers as an acceleration instead of a
velocity. Each tick the reference velocity grows by `a * dt`, with `a` capped at
`MAX_ACCEL`; the speed and travel limits above still apply. Zero acceleration
keeps the current velocity, so stopping takes a negative acceleration, `S`, or the
watchdog. Without `Z` (homing) there are no soft limits, only the switches.

Try it with `python teleop.py --fake --accel`. The current PPO policy outputs
velocities, so it must not be sent with `A`: it would need the simulator changed
to acceleration actions and a new training run.

## Safety behaviour

| Event | Response |
|---|---|
| No `V`/`S` for 150 ms (also at boot) | Target 0, ramped down at `MAX_ACCEL`; `WATCHDOG` flag |
| `S` | Same ramp, until the next `V` |
| E-stop input opens (IO4) | PWM 0 at once, latched until the input is closed **and** `C` is sent |
| Limit switch opens | No motion toward that switch, at once; motion away is allowed |
| Serial line too long / bad numbers | Ignored, `E ...` reply |

The e-stop input only tells the firmware. The hardware e-stop must still cut the
24 V (see `docs/architecture.md`).

## Before the first powered test (in order)

1. Flash with the drivers **unpowered**. Open the GUI, check 100 state lines per
   second and that the `LIM`/`ESTOP` flags change when you press each switch.
   With nothing on the inputs every switch reads open, so nothing moves: that is
   intended. `BENCH_MODE 1` ignores the inputs for a bare board on the desk only.
2. Set `LIM_X_MIN` ... `LIM_Y_MAX` to match where each switch is mounted.
3. Check the gantry layout: `KINEMATICS_COREXY` is 1 (CoreXY, from the CAD). 0 is one motor per axis.
4. Turn each motor by hand and check the encoder `x`/`y` change in the right
   direction (`ENCODERn_INVERT`). Measure `METERS_PER_COUNT` by moving a known
   distance.
5. Belts off or mallet free: power the drivers with a low `MAX_DUTY`, nudge each
   axis with the keyboard at 10% speed, fix `MOTORn_INVERT`.
6. Measure `V_AT_FULL_DUTY`, then try `VEL_KP` (and later `VEL_KI`) small.

## Known issues to check

- **GPIO4 (e-stop)** may also drive the WROOM board's RGB LED. See open item 4 in
  `docs/pcb.md`. The input should still read correctly.
- GPIO36/39 (encoder 2) have an ESP32 errata about false interrupts when the ADC
  or Wi-Fi is used. This firmware uses neither.
- Encoder counting uses interrupts on every edge. Fine for tens of thousands of
  edges per second; if counts get lost at top speed, move to the ESP32's hardware
  pulse counter (PCNT).
- Opening the serial port may reset the board.
