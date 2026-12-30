"""PC side of the serial protocol in docs/serial-protocol.md.

Only formatting and parsing lives here, so the GUI, the fake device, a logger or
a future Kalman filter can all share it.
"""

BAUD = 921600

# State line flag bits (keep in step with StatusBits in the firmware's main.cpp)
FLAG_HOMED          = 0x001
FLAG_WATCHDOG       = 0x002
FLAG_ESTOP_LATCHED  = 0x004
FLAG_ESTOP_INPUT    = 0x008
FLAG_LIM1           = 0x010   # LIM2 = 0x020, LIM3 = 0x040, LIM4 = 0x080
FLAG_X_LIMITED      = 0x100
FLAG_Y_LIMITED      = 0x200
FLAG_SPEED_LIMITED  = 0x400
FLAG_BENCH          = 0x800

FLAG_NAMES = {
    FLAG_HOMED: "HOMED",
    FLAG_WATCHDOG: "WATCHDOG",
    FLAG_ESTOP_LATCHED: "ESTOP_LATCHED",
    FLAG_ESTOP_INPUT: "ESTOP_INPUT",
    FLAG_LIM1: "LIM1",
    FLAG_LIM1 << 1: "LIM2",
    FLAG_LIM1 << 2: "LIM3",
    FLAG_LIM1 << 3: "LIM4",
    FLAG_X_LIMITED: "X_LIMITED",
    FLAG_Y_LIMITED: "Y_LIMITED",
    FLAG_SPEED_LIMITED: "SPEED_LIMITED",
    FLAG_BENCH: "BENCH",
}

STATE_FIELDS = ("t_us", "ack_seq", "x", "y", "vx", "vy",
                "vref_x", "vref_y", "vcmd_x", "vcmd_y", "duty1", "duty2", "flags")


# ---------------------------------------------------------------- PC -> ESP32

def velocity_command(seq, vx, vy):
    return f"V {seq} {vx:.4f} {vy:.4f}\n".encode("ascii")


def accel_command(seq, ax, ay):
    return f"A {seq} {ax:.4f} {ay:.4f}\n".encode("ascii")


def stop_command():
    return b"S\n"


def set_position_command(x, y):
    return f"Z {x:.4f} {y:.4f}\n".encode("ascii")


def clear_estop_command():
    return b"C\n"


def ping_command():
    return b"P\n"


# ---------------------------------------------------------------- ESP32 -> PC

def parse_state(line):
    """'T ...' line -> dict, or None if the line is not a valid state line."""
    parts = line.split()
    if len(parts) != 1 + len(STATE_FIELDS) or parts[0] != "T":
        return None
    try:
        state = {
            "t_us": int(parts[1]),
            "ack_seq": int(parts[2]),
            "flags": int(parts[13], 16),
        }
        for name, text in zip(STATE_FIELDS[2:12], parts[3:13]):
            state[name] = float(text)
    except ValueError:
        return None
    return state


def parse_info(line):
    """'I key=value ...' line -> dict of strings, or None."""
    parts = line.split()
    if not parts or parts[0] != "I":
        return None
    info = {}
    for part in parts[1:]:
        key, sep, value = part.partition("=")
        if sep:
            info[key] = value
    return info


def flag_names(flags):
    return [name for bit, name in FLAG_NAMES.items() if flags & bit]


class LineSplitter:
    """Collects bytes from the port and hands back complete text lines."""

    def __init__(self, max_line=512):
        self.buffer = bytearray()
        self.max_line = max_line

    def feed(self, data):
        self.buffer.extend(data)
        lines = []
        while True:
            end = self.buffer.find(b"\n")
            if end < 0:
                break
            raw = bytes(self.buffer[:end]).rstrip(b"\r")
            del self.buffer[:end + 1]
            # Bootloader noise at reset is not ASCII: drop what cannot be decoded
            lines.append(raw.decode("ascii", errors="replace"))
        if len(self.buffer) > self.max_line:
            self.buffer.clear()
        return lines
