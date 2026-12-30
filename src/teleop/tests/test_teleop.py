"""Tests for protocol.py and the fake ESP32. Run from src/teleop:

    python -m unittest discover -s tests
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fake_device  # noqa: E402
import protocol  # noqa: E402


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def run(device, clock, seconds, command=None):
    """Advance the fake by `seconds`, re-sending `command` every 20 ms like the GUI."""
    splitter = protocol.LineSplitter()
    states, other = [], []
    end = clock.now + seconds
    while clock.now < end - 1e-9:
        if command is not None:
            device.write(command)
        clock.now += 0.02
        for line in splitter.feed(device.read(device.in_waiting)):
            state = protocol.parse_state(line)
            (states if state else other).append(state or line)
    return states, other


class ProtocolTests(unittest.TestCase):
    def test_parse_state(self):
        state = protocol.parse_state("T 123456 7 0.10000 0.20000 1.0 -1.0 0.5 0.5 0.6 0.6 0.1 -0.1 105")
        self.assertEqual(state["t_us"], 123456)
        self.assertEqual(state["ack_seq"], 7)
        self.assertAlmostEqual(state["vy"], -1.0)
        self.assertEqual(state["flags"], 0x105)
        self.assertEqual(protocol.flag_names(state["flags"]), ["HOMED", "ESTOP_LATCHED", "X_LIMITED"])

    def test_rejects_garbage(self):
        self.assertIsNone(protocol.parse_state("T 1 2 3"))
        self.assertIsNone(protocol.parse_state("ets Jun  8 2016 00:22:57"))
        self.assertIsNone(protocol.parse_state("T a b c d e f g h i j k l m"))

    def test_splitter_handles_partial_lines(self):
        s = protocol.LineSplitter()
        self.assertEqual(s.feed(b"K S\r\nT 1"), ["K S"])
        self.assertEqual(s.feed(b" 2\n"), ["T 1 2"])

    def test_commands(self):
        self.assertEqual(protocol.velocity_command(3, 0.5, -0.25), b"V 3 0.5000 -0.2500\n")
        self.assertEqual(protocol.parse_info("I vmax=2.000 kin=cartesian")["vmax"], "2.000")


class FakeDeviceTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.device = fake_device.FakeESP32(seed=1, clock=self.clock)

    def test_state_rate_and_ack(self):
        states, _ = run(self.device, self.clock, 1.0, protocol.velocity_command(42, 0.0, 0.0))
        self.assertAlmostEqual(len(states), 100, delta=2)
        self.assertEqual(states[-1]["ack_seq"], 42)

    def test_acceleration_limit(self):
        states, _ = run(self.device, self.clock, 0.5, protocol.velocity_command(1, 1.0, 0.0))
        refs = [s["vref_x"] for s in states]
        steps = [b - a for a, b in zip(refs, refs[1:])]
        # 10 ms between state lines at 10 m/s^2 -> at most 0.1 m/s per line
        self.assertLessEqual(max(steps), fake_device.MAX_ACCEL * 0.010 + 1e-3)
        self.assertAlmostEqual(refs[-1], 1.0, places=3)

    def test_speed_limit(self):
        # 0.3 s: long enough to reach top speed, short enough not to hit the far switch
        states, _ = run(self.device, self.clock, 0.3, protocol.velocity_command(1, 5.0, 0.0))
        self.assertAlmostEqual(states[-1]["vref_x"], fake_device.MAX_SPEED, places=3)
        self.assertTrue(states[-1]["flags"] & protocol.FLAG_SPEED_LIMITED)

    def test_watchdog_ramps_to_zero(self):
        run(self.device, self.clock, 0.5, protocol.velocity_command(1, 0.0, 1.0))
        states, _ = run(self.device, self.clock, 0.5)        # nothing sent
        self.assertTrue(states[-1]["flags"] & protocol.FLAG_WATCHDOG)
        self.assertAlmostEqual(states[-1]["vref_y"], 0.0, places=4)
        refs = [s["vref_y"] for s in states]
        self.assertTrue(all(b <= a + 1e-9 for a, b in zip(refs, refs[1:])), "ramps down, never jumps up")

    def test_soft_limit_after_homing(self):
        self.device.write(protocol.set_position_command(*fake_device.START_POSITION))
        states, other = run(self.device, self.clock, 2.0, protocol.velocity_command(1, 2.0, 0.0))
        self.assertIn("K Z", other)
        max_x = max(s["x"] for s in states)
        # The limiter plans its braking from the measured position, but the fake mallet lags the
        # reference by LAG_TIME (30 ms), so it overshoots the soft limit by up to about 2.5 cm at 2 m/s.
        # A real gantry will do the same: that is what WALL_CLEARANCE is for.
        self.assertLessEqual(max_x, fake_device.X_MAX + 0.030)
        self.assertLess(max_x, fake_device.TABLE_WIDTH - fake_device.MALLET_RADIUS, "never reaches the wall")
        self.assertTrue(states[-1]["flags"] & protocol.FLAG_HOMED)

    def test_stop_command(self):
        run(self.device, self.clock, 0.5, protocol.velocity_command(1, 1.0, 0.0))
        states, other = run(self.device, self.clock, 0.5, protocol.stop_command())
        self.assertIn("K S", other)
        self.assertAlmostEqual(states[-1]["vref_x"], 0.0, places=4)


if __name__ == "__main__":
    unittest.main()
