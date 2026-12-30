#!/usr/bin/env python3
"""Teleop GUI: drive the robot's mallet by hand over USB serial.

    python teleop.py --fake          # no hardware: a pretend ESP32 in this process
    python teleop.py --port COM5     # real ESP32
    python teleop.py                 # pick a port from a list
    python teleop.py --list          # print the serial ports and quit

The table is drawn like src/AI_SIm/simulation.py, with the robot's half at the top.
Protocol: docs/serial-protocol.md.
"""

import argparse
import csv
import sys
import time
from pathlib import Path

import pygame

import protocol

# ---------------------------------------------------------------- layout (same as the simulator)
WINDOW_WIDTH  = 700
WINDOW_HEIGHT = 900
FPS           = 120
TABLE_MARGIN  = 45
TABLE_RECT = pygame.Rect(TABLE_MARGIN, TABLE_MARGIN,
                         WINDOW_WIDTH - 2 * TABLE_MARGIN, WINDOW_HEIGHT - 2 * TABLE_MARGIN)
GOAL_WIDTH = 230
GOAL_LEFT  = WINDOW_WIDTH // 2 - GOAL_WIDTH // 2
GOAL_RIGHT = GOAL_LEFT + GOAL_WIDTH

TABLE_LENGTH     = 54 * 0.0254                       # m
PIXELS_PER_METER = TABLE_RECT.height / TABLE_LENGTH
MALLET_RADIUS    = 30                                # px, as in the sim

BACKGROUND  = (18, 25, 32)
TABLE_COLOR = (28, 102, 122)
LINE_COLOR  = (218, 238, 240)
ROBOT_COLOR = (65, 153, 255)
TEXT_COLOR  = (240, 245, 247)
COMMAND_COLOR = (246, 211, 45)
WARN_COLOR  = (239, 76, 86)
DIM_COLOR   = (120, 150, 160)

# ---------------------------------------------------------------- control
SEND_RATE_HZ   = 50       # commands per second (the firmware watchdog is 150 ms)
CHASE_GAIN     = 8.0      # 1/s: mouse chase velocity = gain * distance (homed only)
JOYSTICK_RANGE = 120      # px of mouse drag that means full speed (not homed)
DEFAULT_VMAX   = 2.0      # m/s, replaced by the firmware's I line
HOME_POSITION  = (TABLE_RECT.width / 2 / PIXELS_PER_METER, 0.10 * TABLE_LENGTH)  # m, centre, 10% from the wall
LOG_DIR = Path(__file__).resolve().parent / "logs"


def to_screen(x, y):
    """Robot frame (m) -> window pixels. x across, y away from the robot's wall (top)."""
    return pygame.Vector2(TABLE_RECT.left + x * PIXELS_PER_METER, TABLE_RECT.top + y * PIXELS_PER_METER)


def to_table(pixel):
    return ((pixel[0] - TABLE_RECT.left) / PIXELS_PER_METER, (pixel[1] - TABLE_RECT.top) / PIXELS_PER_METER)


def draw_table(surface):
    """Same drawing as draw_table in src/AI_SIm/simulation.py."""
    surface.fill(BACKGROUND)
    pygame.draw.rect(surface, TABLE_COLOR, TABLE_RECT, border_radius=26)
    pygame.draw.rect(surface, LINE_COLOR, TABLE_RECT, width=4, border_radius=26)
    pygame.draw.line(surface, LINE_COLOR, (TABLE_RECT.left, TABLE_RECT.centery),
                     (TABLE_RECT.right, TABLE_RECT.centery), width=3)
    pygame.draw.circle(surface, LINE_COLOR, TABLE_RECT.center, 75, width=3)
    pygame.draw.line(surface, BACKGROUND, (GOAL_LEFT, TABLE_RECT.top), (GOAL_RIGHT, TABLE_RECT.top), width=7)
    pygame.draw.line(surface, BACKGROUND, (GOAL_LEFT, TABLE_RECT.bottom), (GOAL_RIGHT, TABLE_RECT.bottom), width=7)


def draw_arrow(surface, color, start, velocity, width=3):
    """Arrow for a velocity in m/s, drawn at 0.25 s of travel."""
    end = start + pygame.Vector2(velocity) * PIXELS_PER_METER * 0.25
    if (end - start).length() < 3:
        return
    pygame.draw.line(surface, color, start, end, width)
    direction = (end - start).normalize()
    side = pygame.Vector2(-direction.y, direction.x)
    pygame.draw.polygon(surface, color, [end, end - direction * 12 + side * 6, end - direction * 12 - side * 6])


# ---------------------------------------------------------------- serial
def list_ports():
    from serial.tools import list_ports as lp
    return sorted(lp.comports(), key=lambda p: p.device)


def open_serial(port, baud):
    import serial
    link = serial.Serial()
    link.port = port
    link.baudrate = baud
    link.timeout = 0
    link.write_timeout = 0.05
    link.dtr = False     # keep EN / IO0 alone so the ESP32 does not reset (not every board obeys)
    link.rts = False
    link.open()
    return link


def pick_port(screen, font, clock):
    """Simple port picker drawn in the window. Returns a port name, 'FAKE' or None."""
    while True:
        ports = list_ports()
        draw_table(screen)
        lines = ["Pick the ESP32's serial port:", ""]
        lines += [f"{i + 1}: {p.device}  {p.description}" for i, p in enumerate(ports[:9])]
        if not ports:
            lines.append("(no serial ports found, plug the board in)")
        lines += ["", "F: fake device (no hardware)", "R: refresh     Esc: quit"]
        for i, text in enumerate(lines):
            screen.blit(font.render(text, True, TEXT_COLOR), (TABLE_RECT.left + 20, TABLE_RECT.top + 40 + i * 30))
        pygame.display.flip()
        clock.tick(30)
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                return None
            if event.type == pygame.KEYDOWN:
                if event.key == pygame.K_ESCAPE:
                    return None
                if event.key == pygame.K_f:
                    return "FAKE"
                if pygame.K_1 <= event.key <= pygame.K_9 and event.key - pygame.K_1 < len(ports):
                    return ports[event.key - pygame.K_1].device


# ---------------------------------------------------------------- log
class SessionLog:
    """CSV with one row per command sent (tx) and per state line received (rx)."""

    COLUMNS = ["kind", "pc_time", "seq", "cmd_vx", "cmd_vy"] + list(protocol.STATE_FIELDS) + ["text"]

    def __init__(self, path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.file = open(path, "w", newline="")
        self.writer = csv.writer(self.file)
        self.writer.writerow(self.COLUMNS)

    def tx(self, pc_time, seq, vx, vy, text):
        self.writer.writerow(["tx", f"{pc_time:.6f}", seq, f"{vx:.4f}", f"{vy:.4f}"]
                             + [""] * len(protocol.STATE_FIELDS) + [text])

    def rx(self, pc_time, state):
        values = [state[name] for name in protocol.STATE_FIELDS]
        values[-1] = f"{state['flags']:x}"
        self.writer.writerow(["rx", f"{pc_time:.6f}", "", "", ""] + values + [""])

    def other(self, pc_time, line):
        self.writer.writerow(["msg", f"{pc_time:.6f}", "", "", ""] + [""] * len(protocol.STATE_FIELDS) + [line])

    def close(self):
        self.file.close()


# ---------------------------------------------------------------- app
class Teleop:
    def __init__(self, link, log, accel=False):
        self.link = link
        self.log = log
        self.accel = accel           # keys and drag command acceleration instead of velocity
        self.splitter = protocol.LineSplitter()
        self.state = None
        self.state_time = None
        self.info = {}
        self.messages = []           # last few K/E/# lines
        self.vmax = DEFAULT_VMAX
        self.speed_scale = 0.5       # fraction of vmax for keyboard and mouse
        self.seq = 0
        self.sent = {}               # seq -> pc send time, for the ack latency
        self.ack_latency = None
        self.command = pygame.Vector2()
        self.stop_latched = False
        self.drag_start = None
        self.mouse_target = None
        self.rx_times = []
        self.link_error = None
        self.next_send = 0.0
        self.send(protocol.ping_command())

    # -------- serial
    def send(self, data, seq=None, vx=0.0, vy=0.0):
        now = time.perf_counter()
        try:
            self.link.write(data)
        except Exception as error:   # unplugged cable, write timeout
            self.link_error = str(error)
            return
        if self.log:
            self.log.tx(now, "" if seq is None else seq, vx, vy, data.decode().strip())

    def poll(self):
        try:
            waiting = self.link.in_waiting
            data = self.link.read(waiting) if waiting else b""
        except Exception as error:
            self.link_error = str(error)
            return
        now = time.perf_counter()
        for line in self.splitter.feed(data):
            state = protocol.parse_state(line)
            if state:
                self.state, self.state_time = state, now
                self.rx_times.append(now)
                if state["ack_seq"] in self.sent:
                    self.ack_latency = now - self.sent.pop(state["ack_seq"])
                    self.sent = {s: t for s, t in self.sent.items() if s > state["ack_seq"]}
                if self.log:
                    self.log.rx(now, state)
                continue
            info = protocol.parse_info(line)
            if info is not None:
                self.info = info
                self.vmax = float(info.get("vmax", self.vmax))
            elif line[:1] in ("K", "E", "#"):
                self.messages = (self.messages + [line])[-4:]
            else:
                continue          # bootloader noise
            if self.log:
                self.log.other(now, line)
        self.rx_times = [t for t in self.rx_times if now - t < 1.0]

    @property
    def homed(self):
        return bool(self.state and self.state["flags"] & protocol.FLAG_HOMED)

    def mallet_position(self):
        """Reported position in m. Before homing it is relative to power-up, so draw it from HOME."""
        if not self.state:
            return None
        x, y = self.state["x"], self.state["y"]
        if not self.homed:
            x, y = x + HOME_POSITION[0], y + HOME_POSITION[1]
        return x, y

    # -------- input
    def handle_event(self, event):
        if event.type == pygame.KEYDOWN:
            if event.key == pygame.K_SPACE:
                self.stop_latched = True
                self.send(protocol.stop_command())
            elif event.key == pygame.K_RETURN:
                self.stop_latched = False
            elif event.key == pygame.K_h:
                self.send(protocol.set_position_command(*HOME_POSITION))
            elif event.key == pygame.K_c:
                self.send(protocol.clear_estop_command())
            elif event.key in (pygame.K_EQUALS, pygame.K_PLUS, pygame.K_KP_PLUS):
                self.speed_scale = min(1.0, self.speed_scale + 0.1)
            elif event.key in (pygame.K_MINUS, pygame.K_KP_MINUS):
                self.speed_scale = max(0.1, self.speed_scale - 0.1)
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            self.drag_start = pygame.Vector2(event.pos)
        elif event.type == pygame.MOUSEBUTTONUP and event.button == 1:
            self.drag_start = None          # release = zero velocity on the next send

    def desired_velocity(self):
        limit = self.vmax * self.speed_scale
        self.mouse_target = None
        if self.stop_latched:
            return pygame.Vector2()

        keys = pygame.key.get_pressed()
        direction = pygame.Vector2(
            int(keys[pygame.K_d] or keys[pygame.K_RIGHT]) - int(keys[pygame.K_a] or keys[pygame.K_LEFT]),
            int(keys[pygame.K_s] or keys[pygame.K_DOWN]) - int(keys[pygame.K_w] or keys[pygame.K_UP]),
        )
        if direction.length_squared():
            return direction.normalize() * limit

        if self.drag_start is not None and pygame.mouse.get_pressed()[0]:
            mouse = pygame.Vector2(pygame.mouse.get_pos())
            position = self.mallet_position()
            if self.homed and position:
                # Chase the mouse like the sim's mouse_action, slowing down near it
                self.mouse_target = mouse
                error = pygame.Vector2(to_table(mouse)) - pygame.Vector2(position)
                velocity = error * CHASE_GAIN
            else:
                # Position unknown: drag acts as a joystick from where you clicked
                velocity = (mouse - self.drag_start) / JOYSTICK_RANGE * limit
            if velocity.length() > limit:
                velocity.scale_to_length(limit)
            return velocity
        return pygame.Vector2()

    def update(self):
        self.poll()
        self.command = self.desired_velocity()
        now = time.perf_counter()
        if now >= self.next_send:
            self.next_send = now + 1.0 / SEND_RATE_HZ
            if self.stop_latched:
                self.send(protocol.stop_command())
            else:
                self.seq += 1
                self.sent[self.seq] = now
                data, x, y = protocol.velocity_command(self.seq, self.command.x, self.command.y), self.command.x, self.command.y
                limit = self.vmax * self.speed_scale
                # --accel: full input = full acceleration. No input still sends velocity 0, so letting go brakes
                if self.accel and self.command.length_squared() and limit:
                    amax = float(self.info.get("amax", 0.0))
                    x, y = self.command.x / limit * amax * self.speed_scale, self.command.y / limit * amax * self.speed_scale
                    data = protocol.accel_command(self.seq, x, y)
                self.send(data, self.seq, x, y)

    def shutdown(self):
        for _ in range(3):
            self.send(protocol.stop_command())
            time.sleep(0.02)

    # -------- drawing
    def draw(self, screen, font, small):
        draw_table(screen)

        # Soft travel limits from the firmware's I line
        try:
            corner_a = to_screen(float(self.info["xmin"]), float(self.info["ymin"]))
            corner_b = to_screen(float(self.info["xmax"]), float(self.info["ymax"]))
            pygame.draw.rect(screen, DIM_COLOR, pygame.Rect(corner_a, corner_b - corner_a), width=1)
        except (KeyError, ValueError):
            pass
        pygame.draw.circle(screen, DIM_COLOR, to_screen(*HOME_POSITION), 5)

        position = self.mallet_position()
        if position:
            centre = to_screen(*position)
            if self.homed:
                pygame.draw.circle(screen, ROBOT_COLOR, centre, MALLET_RADIUS)
                pygame.draw.circle(screen, LINE_COLOR, centre, MALLET_RADIUS, width=3)
            else:
                pygame.draw.circle(screen, ROBOT_COLOR, centre, MALLET_RADIUS, width=3)
                screen.blit(small.render("not homed (H)", True, TEXT_COLOR), centre + (MALLET_RADIUS + 6, -8))
            draw_arrow(screen, COMMAND_COLOR, centre, self.command)
            draw_arrow(screen, LINE_COLOR, centre, (self.state["vx"], self.state["vy"]))
        if self.mouse_target is not None:
            pygame.draw.circle(screen, COMMAND_COLOR, self.mouse_target, 8, width=2)
        if self.drag_start is not None and not self.homed:
            pygame.draw.line(screen, COMMAND_COLOR, self.drag_start, pygame.mouse.get_pos(), 1)

        # Top line: link
        link = f"{self.link.port}  {len(self.rx_times)} state/s"
        if self.ack_latency is not None:
            link += f"  cmd->ack {self.ack_latency * 1000:.0f} ms"
        if self.state_time is None or time.perf_counter() - self.state_time > 0.5:
            link += "  NO DATA"
        if self.link_error:
            link = f"{self.link.port}  ERROR: {self.link_error}"
        screen.blit(font.render(link, True, TEXT_COLOR), (TABLE_RECT.left, 12))

        # Readout on the empty (user) half of the table
        rows = [f"sent    vx {self.command.x:+.3f}  vy {self.command.y:+.3f} m/s   (speed {self.speed_scale:.0%} of {self.vmax:.1f})"]
        if self.state:
            s = self.state
            rows += [
                f"target  vx {s['vcmd_x']:+.3f}  vy {s['vcmd_y']:+.3f}   after limits",
                f"ramped  vx {s['vref_x']:+.3f}  vy {s['vref_y']:+.3f}   after accel limit",
                f"actual  vx {s['vx']:+.3f}  vy {s['vy']:+.3f}   encoders",
                f"pos     x  {s['x']:.4f}   y  {s['y']:.4f} m" + ("" if self.homed else "  (relative)"),
                f"duty    {s['duty1']:+.2f}  {s['duty2']:+.2f}     t {s['t_us'] / 1e6:.2f} s   ack {s['ack_seq']}",
                "flags   " + (" ".join(protocol.flag_names(s["flags"])) or "-"),
            ]
        else:
            rows.append("waiting for state lines from the ESP32 ...")
        rows += self.messages[-2:]
        top = TABLE_RECT.centery + 95
        for i, text in enumerate(rows):
            screen.blit(small.render(text, True, TEXT_COLOR), (TABLE_RECT.left + 18, top + i * 24))

        banner = None
        if self.stop_latched:
            banner = "STOPPED  (Enter to release)"
        elif self.state and self.state["flags"] & protocol.FLAG_ESTOP_LATCHED:
            banner = "E-STOP LATCHED  (release it, then C)"
        if banner:
            text = font.render(banner, True, TEXT_COLOR)
            box = text.get_rect(center=(WINDOW_WIDTH // 2, TABLE_RECT.centery + 55)).inflate(24, 12)
            pygame.draw.rect(screen, WARN_COLOR, box, border_radius=8)
            screen.blit(text, text.get_rect(center=box.center))

        help_text = "Drag mouse or WASD/arrows   Space STOP   H home   C clear e-stop   +/- speed   Esc quit"
        screen.blit(small.render(help_text, True, TEXT_COLOR), (TABLE_RECT.left - 20, WINDOW_HEIGHT - 32))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", help="serial port, for example COM5")
    parser.add_argument("--fake", action="store_true", help="use the built-in fake ESP32")
    parser.add_argument("--baud", type=int, default=protocol.BAUD)
    parser.add_argument("--list", action="store_true", help="list serial ports and exit")
    parser.add_argument("--log", type=Path, help="CSV log path (default: logs/teleop_<time>.csv)")
    parser.add_argument("--no-log", action="store_true")
    parser.add_argument("--accel", action="store_true", help="keys and drag command acceleration (A) instead of velocity (V)")
    args = parser.parse_args(argv)

    if args.list:
        for p in list_ports():
            print(f"{p.device}\t{p.description}")
        return 0

    pygame.init()
    screen = pygame.display.set_mode((WINDOW_WIDTH, WINDOW_HEIGHT))
    pygame.display.set_caption("Air Hockey teleop")
    clock = pygame.time.Clock()
    font = pygame.font.Font(None, 29)
    small = pygame.font.Font(None, 23)

    port = "FAKE" if args.fake else args.port
    if port is None:
        port = pick_port(screen, font, clock)
        if port is None:
            pygame.quit()
            return 0

    if port == "FAKE":
        from fake_device import FakeESP32
        link = FakeESP32()
    else:
        try:
            link = open_serial(port, args.baud)
        except Exception as error:
            pygame.quit()
            print(f"could not open {port}: {error}", file=sys.stderr)
            return 1

    log = None
    if not args.no_log:
        path = args.log or LOG_DIR / time.strftime("teleop_%Y%m%d_%H%M%S.csv")
        log = SessionLog(path)
        print(f"logging to {path}")

    app = Teleop(link, log, args.accel)
    running = True
    try:
        while running:
            clock.tick(FPS)
            for event in pygame.event.get():
                if event.type == pygame.QUIT or (event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE):
                    running = False
                else:
                    app.handle_event(event)
            app.update()
            app.draw(screen, font, small)
            pygame.display.flip()
    finally:
        app.shutdown()
        link.close()
        if log:
            log.close()
        pygame.quit()
    return 0


if __name__ == "__main__":
    sys.exit(main())
