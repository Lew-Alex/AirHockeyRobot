# Serial protocol: PC <-> ESP32 (teleop v1)

Status: **written**, used by `src/teleop/teleop.py` and
`src/firmware/teleop_esp32`. Tested only against the Python fake device
(`teleop.py --fake`), not on a real ESP32 yet.

## Link

- USB serial (the board's USB-UART chip), **921600 baud**, 8N1, no flow control.
  The baud rate is `SERIAL_BAUD` in `src/firmware/teleop_esp32/include/config.h`
  and `BAUD` in `src/teleop/protocol.py`; change both together.
- Plain ASCII, one message per line, ended by `\n` (a `\r` before it is ignored).
  Fields are separated by single spaces. You can type commands by hand in any
  serial monitor (PlatformIO: `pio device monitor -b 921600`).
- Units are SI: metres, metres per second, seconds or microseconds.
- Opening the port can reset an ESP32 board (DTR/RTS are wired to EN/IO0). The
  GUI keeps DTR and RTS low to avoid it, but expect a reset on some boards.

## Coordinate frame (robot side of the table)

```text
            robot's back wall (goal)        y = 0
   x = 0 +----------------------------+ x = TABLE_WIDTH
         |          robot half        |
         |                            |  y grows toward the centre line
         +----------------------------+ y = TABLE_LENGTH / 2 (centre line)
```

- `x`: across the table, 0 at the left wall as drawn in the GUI (robot at top).
- `y`: distance from the robot's own back wall toward the centre line.
- Position is only meaningful after a `Z` command has told the firmware where the
  mallet is ("homed" flag). There is no automatic limit-switch homing yet.

## PC -> ESP32 commands

| Command | Meaning |
|---|---|
| `V <seq> <vx> <vy>` | Velocity command in m/s. `seq` is an unsigned integer the PC increments for every command; the firmware echoes the last one it accepted. Feeds the watchdog. |
| `A <seq> <ax> <ay>` | Acceleration command in m/s², capped at `MAX_ACCEL`. The firmware adds it up into the velocity reference, so `A <seq> 0 0` holds the current velocity (it does not stop). Speed limit, travel limits and watchdog work as for `V`. |
| `S` | Stop: target velocity becomes 0 (the mallet still ramps down at the acceleration limit). Feeds the watchdog. |
| `Z <x> <y>` | "The mallet centre is now at (x, y) metres." Sets the position and the homed flag, which turns on the soft travel limits. |
| `C` | Clear a latched e-stop. Refused while the e-stop input is still open. |
| `P` | Ping: the firmware answers with an `I` line. |

The firmware sends `K <letter>` after a successful `S`, `Z` or `C`, and
`E <reason>` for anything it rejects. `V` is not acknowledged one by one; use the
`ack_seq` field of the state line instead.

**Watchdog:** if no `V`, `A` or `S` arrives for `WATCHDOG_MS` (150 ms), the target
velocity becomes 0 and the mallet ramps to a stop. The GUI sends a command every
20 ms (50 Hz), including zeros, so the watchdog only fires if the PC, the cable or
the GUI stops.

## ESP32 -> PC messages

### State line `T` (every 10 ms, 100 Hz)

```text
T <t_us> <ack_seq> <x> <y> <vx> <vy> <vref_x> <vref_y> <vcmd_x> <vcmd_y> <duty1> <duty2> <flags>
```

| Field | Unit | Meaning |
|---|---|---|
| `t_us` | µs | ESP32 time since boot (64-bit, does not wrap in practice). Sampled when the line is built, right after a control tick. |
| `ack_seq` | | `seq` of the last `V` command accepted. |
| `x`, `y` | m | Position from the encoders (relative until homed). |
| `vx`, `vy` | m/s | Measured velocity: encoder differences, low-pass filtered (about 20 ms). |
| `vref_x`, `vref_y` | m/s | The ramped velocity the controller is tracking (after speed, accel and travel limits). |
| `vcmd_x`, `vcmd_y` | m/s | The target after the speed limit, travel limits, switches and watchdog, before the ramp. |
| `duty1`, `duty2` | -1..1 | PWM duty sent to motor 1 and 2 (sign = DIR pin). |
| `flags` | hex | Bit field, below. |

Flag bits:

| Bit | Name | Meaning |
|---|---|---|
| 0 (0x001) | `HOMED` | A `Z` command set the position; soft travel limits are active. |
| 1 (0x002) | `WATCHDOG` | No command for longer than `WATCHDOG_MS`; target forced to 0. |
| 2 (0x004) | `ESTOP_LATCHED` | E-stop was seen; outputs are off until `C`. |
| 3 (0x008) | `ESTOP_INPUT` | The e-stop input reads open right now. |
| 4-7 (0x010-0x080) | `LIM1`..`LIM4` | Limit switch input reads open (pressed or wire broken). |
| 8 (0x100) | `X_LIMITED` | Soft travel limit or switch is reducing the x target. |
| 9 (0x200) | `Y_LIMITED` | Same for y. |
| 10 (0x400) | `SPEED_LIMITED` | Requested speed was above `MAX_SPEED` and was scaled down. |
| 11 (0x800) | `BENCH_MODE` | Firmware built with `BENCH_MODE 1`: switch and e-stop inputs ignored. |

### Info line `I`

Sent at boot and in reply to `P`, as `key=value` pairs, for example:

```text
I fw=teleop-0.1 vmax=2.000 amax=10.000 wd_ms=150 rate_hz=100 xmin=0.081 xmax=0.952 ymin=0.137 ymax=0.635 kin=cartesian bench=0
```

### Other lines

- `K <letter>`: command accepted (`S`, `Z`, `C`).
- `E <reason>`: command rejected or a fault, for example `E bad_command`.
- `# ...`: free text for humans (boot banner). Ignore it.
- Anything else (for example the ESP32 ROM bootloader's text at reset) is not
  protocol and must be ignored.

## Logging for the Kalman filter

The GUI writes one CSV per session in `src/teleop/logs/`. Every row has the PC's
own receive or send time (`time.perf_counter()`), so both clocks are in the log:

- `rx` rows: one per `T` line, with every field above.
- `tx` rows: one per command sent, with its `seq` and velocity.

`ack_seq` plus the two clocks lets you estimate the command latency (PC send ->
ESP32 accept) and the offset between the clocks, which a Kalman filter needs to
line up commands (the "input") with encoder measurements.

## Not in v1 (possible later)

Checksums or binary framing, automatic homing on the limit switches, sending the
raw encoder counts, a position command, setting limits at run time.
