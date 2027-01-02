"""Physics checks for the MuJoCo table (no graphics needed).

    python -m unittest test_env
"""

import unittest

import numpy as np

import env as sim


class TableTest(unittest.TestCase):

    def setUp(self):
        self.env = sim.AirHockeyMujoco(seed=0)
        # Mallets out of the way, in their corners
        self.env.set_body("robot", (0.25, 0.55))
        self.env.set_body("opponent", (0.25, -0.55))

    def shoot(self, position, velocity, steps):
        self.env.set_body("puck", position, velocity)
        for _ in range(steps):
            goal = self.env.step((0, 0))
            if goal:
                return goal
        return 0

    def test_wall_bounce_keeps_most_of_the_speed(self):
        for speed in (0.5, 1.5, 3.0):
            steps = int(0.45 / speed * sim.CONTROL_HZ)
            self.shoot((0.0, 0.2), (speed, 0.0), steps)
            after = self.env.velocity("puck")[0]
            self.assertLess(after, 0)
            # Adds back what drag took, leaving what the bounce took
            kept = (-after + sim.PUCK_DRAG * steps / sim.CONTROL_HZ) / speed
            self.assertTrue(0.85 < kept < 0.95, f"{speed} m/s kept {kept:.2f} of its speed in the bounce")

    def test_goals(self):
        self.assertEqual(self.shoot((0.0, 0.0), (0.0, -2.0), 60), 1)
        self.env.reset()
        self.env.set_body("robot", (0.25, 0.55))
        self.assertEqual(self.shoot((0.0, 0.0), (0.0, 2.0), 60), -1)

    def test_end_rail_beside_the_goal_is_solid(self):
        self.assertEqual(self.shoot((-0.19, 0.0), (0.0, -2.0), 30), 0)
        self.assertGreater(self.env.velocity("puck")[1], 0)

    def test_puck_never_leaves_the_table(self):
        rng = np.random.default_rng(1)
        for _ in range(20):
            self.env.reset()
            angle = rng.uniform(0, 2 * np.pi)
            self.env.set_body("puck", (0.0, 0.0), 3.0 * np.array([np.cos(angle), np.sin(angle)]))
            for _ in range(2 * sim.CONTROL_HZ):
                if self.env.step(rng.uniform(-1, 1, 2), rng.uniform(-1, 1, 2)):
                    break
                x, y = self.env.position("puck")
                self.assertLess(abs(x), sim.HALF_WIDTH)
                self.assertLess(abs(y), sim.HALF_LENGTH + 0.02)
                # Inside the rounded corners too
                corner = np.maximum(np.abs([x, y]) - [sim.HALF_WIDTH - sim.CORNER_RADIUS, sim.HALF_LENGTH - sim.CORNER_RADIUS], 0)
                self.assertLess(np.linalg.norm(corner), sim.CORNER_RADIUS)

    def test_mallets_stay_on_their_half(self):
        for direction in ((0, 1), (0, -1), (1, 0), (-1, 0)):
            for _ in range(sim.CONTROL_HZ):
                self.env.step(direction, direction)
                for body, side in (("robot", 1), ("opponent", -1)):
                    x, y = self.env.position(body)
                    self.assertLessEqual(abs(x), sim.HALF_WIDTH - sim.MALLET_RADIUS + 1e-6)
                    self.assertGreaterEqual(y * side, sim.MALLET_RADIUS - 1e-6)
                    self.assertLessEqual(y * side, sim.HALF_LENGTH - sim.BACK_MARGIN + 1e-6)

    def test_mallet_hit_sends_the_puck_away(self):
        self.env.set_body("robot", (0.0, 0.4))
        self.env.set_body("puck", (0.0, 0.2))
        for _ in range(20):
            self.env.step((0.0, -0.4))
        self.assertLess(self.env.velocity("puck")[1], -1.0)


if __name__ == "__main__":
    unittest.main()
