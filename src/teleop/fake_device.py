"""A pretend ESP32 for testing the GUI with no hardware.

It behaves like a pyserial port (write, read, in_waiting, close) and speaks the
protocol in docs/serial-protocol.md. Inside, it runs a Python copy of the
firmware's limiter (include/motion_limiter.h) at 1 kHz and a crude model of the
gantry: the real velocity lags the reference a little and has some noise.
Time advances with the wall clock whenever the GUI reads.
"""

import math
import random
import time

# Same values as src/firmware/teleop_esp32/include/config.h
MAX_SPEED       = 2.0
MAX_ACCEL       = 10.0
BRAKE_FRACTION  = 0.8
WATCHDOG_S      = 0.150
CONTROL_DT      = 0.001
STATE_PERIOD    = 0.010
TABLE_LENGTH    = 1.3716
TABLE_WIDTH     = 1.0329
MALLET_RADIUS   = 0.0508
WALL_CLEARANCE  = 0.030
X_MIN = MALLET_RADIUS + WALL_CLEARANCE
X_MAX = TABLE_WIDTH - MALLET_RADIUS - WALL_CLEARANCE
Y_MIN = 0.10 * TABLE_LENGTH
Y_MAX = TABLE_LENGTH / 2 - MALLET_RADIUS
V_AT_FULL_DUTY  = 3.0
MAX_DUTY        = 0.50

# Model of the fake gantry (not the firmware)
LAG_TIME        = 0.03     # s, how slowly the "real" mallet follows the reference
VELOCITY_NOISE  = 0.01     # m/s
START_POSITION  = (TABLE_WIDTH / 2, Y_MIN)   # where the fake mallet is at power-up


def stopping_speed(distance, accel):
    return math.sqrt(2 * accel * distance) if distance > 0 else 0.0


def limit_axis(target, pos, lo, hi, homed, switch_lo, switch_hi, brake):
    before = target
    if homed:
        if target > 0:
            target = min(target, stopping_speed(hi - pos, brake))
        if target < 0:
            target = max(target, -stopping_speed(pos - lo, brake))
    if switch_hi and target > 0:
        target = 0.0
    if switch_lo and target < 0:
        target = 0.0
    return target, target != before


class MotionLimiter:
    """Python copy of MotionLimiter in motion_limiter.h."""

    def __init__(self):
        self.ref = [0.0, 0.0]
        self.target = [0.0, 0.0]
        self.flags = 0   # bit 0 x limited, bit 1 y limited, bit 2 speed limited

    def step(self, requested, stop, homed, position, switches, dt, accel_mode=False):
        self.flags = 0
        tx, ty = (0.0, 0.0) if stop else requested
        if accel_mode and not stop:
            a = math.hypot(tx, ty)
            k = MAX_ACCEL / a if a > MAX_ACCEL else 1.0
            tx, ty = self.ref[0] + tx * k * dt, self.ref[1] + ty * k * dt

        speed = math.hypot(tx, ty)
        if speed > MAX_SPEED:
            tx, ty = tx * MAX_SPEED / speed, ty * MAX_SPEED / speed
            self.flags |= 4

        brake = MAX_ACCEL * BRAKE_FRACTION
        x_min_sw, x_max_sw, y_min_sw, y_max_sw = switches
        tx, limited = limit_axis(tx, position[0], X_MIN, X_MAX, homed, x_min_sw, x_max_sw, brake)
        self.flags |= 1 if limited else 0
        ty, limited = limit_axis(ty, position[1], Y_MIN, Y_MAX, homed, y_min_sw, y_max_sw, brake)
        self.flags |= 2 if limited else 0
        self.target = [tx, ty]

        dx, dy = tx - self.ref[0], ty - self.ref[1]
        change = math.hypot(dx, dy)
        max_change = MAX_ACCEL * dt
        if change > max_change:
            dx, dy = dx * max_change / change, dy * max_change / change
        self.ref[0] += dx
        self.ref[1] += dy

        if x_max_sw and self.ref[0] > 0: self.ref[0] = 0.0
        if x_min_sw and self.ref[0] < 0: self.ref[0] = 0.0
        if y_max_sw and self.ref[1] > 0: self.ref[1] = 0.0
        if y_min_sw and self.ref[1] < 0: self.ref[1] = 0.0
        return self.ref


class FakeESP32:
    port = "FAKE"

    def __init__(self, seed=None, clock=time.perf_counter):
        self.clock = clock
        self.rng = random.Random(seed)
        self.limiter = MotionLimiter()
        self.out = bytearray()
        self.inbuf = bytearray()
        self.boot_time = clock()
        self.sim_time = 0.0           # seconds since "boot", advanced in 1 ms ticks
        self.next_state_time = STATE_PERIOD
        self.true_pos = list(START_POSITION)
        self.true_vel = [0.0, 0.0]
        self.encoder_origin = list(START_POSITION)   # encoders read 0 at power-up
        self.offset = [0.0, 0.0]
        self.homed = False
        self.requested = (0.0, 0.0)
        self.accel_mode = False
        self.ack_seq = 0
        self.last_command_time = None
        self.stop_requested = True
        self.estop_latched = False
        self.is_open = True
        self._emit("# fake ESP32 (src/teleop/fake_device.py)")
        self._emit(self._info())

    # -------- pyserial-like interface
    def write(self, data):
        self.inbuf.extend(data)
        while b"\n" in self.inbuf:
            end = self.inbuf.index(b"\n")
            line = self.inbuf[:end].decode("ascii", errors="replace").strip()
            del self.inbuf[:end + 1]
            if line:
                self._handle(line)
        return len(data)

    @property
    def in_waiting(self):
        self._advance()
        return len(self.out)

    def read(self, size=1):
        self._advance()
        data = bytes(self.out[:size])
        del self.out[:size]
        return data

    def close(self):
        self.is_open = False

    # -------- firmware behaviour
    def _emit(self, text):
        self.out.extend(text.encode("ascii") + b"\n")

    def _info(self):
        return (f"I fw=fake-0.1 vmax={MAX_SPEED:.3f} amax={MAX_ACCEL:.3f} wd_ms={int(WATCHDOG_S * 1000)} "
                f"rate_hz={int(round(1 / STATE_PERIOD))} xmin={X_MIN:.3f} xmax={X_MAX:.3f} "
                f"ymin={Y_MIN:.3f} ymax={Y_MAX:.3f} kin=cartesian bench=0")

    def _handle(self, line):
        parts = line.split()
        kind = parts[0]
        try:
            if kind in ("V", "A") and len(parts) == 4:
                vx, vy = float(parts[2]), float(parts[3])
                if not (math.isfinite(vx) and math.isfinite(vy)):
                    raise ValueError
                self.ack_seq = int(parts[1])
                self.requested = (vx, vy)
                self.accel_mode = kind == "A"
                self.stop_requested = False
                self.last_command_time = self.sim_time
            elif kind == "S":
                self.requested = (0.0, 0.0)
                self.stop_requested = True
                self.last_command_time = self.sim_time
                self._emit("K S")
            elif kind == "Z" and len(parts) == 3:
                x, y = float(parts[1]), float(parts[2])
                raw = self._encoder_position()
                self.offset = [x - raw[0], y - raw[1]]
                self.homed = True
                self._emit("K Z")
            elif kind == "C":
                self.estop_latched = False
                self.stop_requested = True
                self._emit("K C")
            elif kind == "P":
                self._emit(self._info())
            else:
                self._emit("E bad_command")
        except ValueError:
            self._emit(f"E bad_{kind}")

    def _encoder_position(self):
        return [self.true_pos[0] - self.encoder_origin[0], self.true_pos[1] - self.encoder_origin[1]]

    def _switches(self):
        # Pretend switches sit 5 mm beyond the soft limits
        x, y = self.true_pos
        return (x < X_MIN - 0.005, x > X_MAX + 0.005, y < Y_MIN - 0.005, y > Y_MAX + 0.005)

    def _advance(self):
        now = self.clock() - self.boot_time
        steps = 0
        while self.sim_time + CONTROL_DT <= now and steps < 2000:   # cap catch-up at 2 s
            self._tick()
            steps += 1
        if steps == 2000:
            self.sim_time = now

    def _tick(self):
        dt = CONTROL_DT
        self.sim_time += dt
        raw = self._encoder_position()
        position = [raw[0] + self.offset[0], raw[1] + self.offset[1]]
        watchdog = self.last_command_time is None or self.sim_time - self.last_command_time > WATCHDOG_S
        switches = self._switches()
        stop = watchdog or self.stop_requested or self.estop_latched
        ref = self.limiter.step(self.requested, stop, self.homed, position, switches, dt, self.accel_mode)

        # Fake gantry: velocity follows the reference with a lag, the frame stops it at the walls
        for i in range(2):
            self.true_vel[i] += (ref[i] - self.true_vel[i]) * dt / LAG_TIME
            self.true_pos[i] += self.true_vel[i] * dt
        lo = (MALLET_RADIUS, MALLET_RADIUS)
        hi = (TABLE_WIDTH - MALLET_RADIUS, TABLE_LENGTH / 2)
        for i in range(2):
            if not lo[i] <= self.true_pos[i] <= hi[i]:
                self.true_pos[i] = min(max(self.true_pos[i], lo[i]), hi[i])
                self.true_vel[i] = 0.0

        if self.sim_time >= self.next_state_time - 1e-9:
            self.next_state_time += STATE_PERIOD
            flags = (0x001 if self.homed else 0) | (0x002 if watchdog else 0) | (0x004 if self.estop_latched else 0)
            for i, pressed in enumerate(switches):
                flags |= (0x010 << i) if pressed else 0
            flags |= (self.limiter.flags & 3) << 8 | (0x400 if self.limiter.flags & 4 else 0)
            vx = self.true_vel[0] + self.rng.gauss(0, VELOCITY_NOISE)
            vy = self.true_vel[1] + self.rng.gauss(0, VELOCITY_NOISE)
            duty = [max(-MAX_DUTY, min(MAX_DUTY, r / V_AT_FULL_DUTY)) for r in ref]
            tgt = self.limiter.target
            self._emit(f"T {int(self.sim_time * 1e6)} {self.ack_seq} {position[0]:.5f} {position[1]:.5f} "
                       f"{vx:.4f} {vy:.4f} {ref[0]:.4f} {ref[1]:.4f} {tgt[0]:.4f} {tgt[1]:.4f} "
                       f"{duty[0]:.3f} {duty[1]:.3f} {flags:x}")
