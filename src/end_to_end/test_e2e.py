"""Checks for the end-to-end code.    python -m unittest test_e2e"""

import os
import unittest

import numpy as np
import torch

from teacher import DEFAULT_TEACHER, Teacher
from env import AirHockeyMujoco
from model import HEIGHT, WIDTH, AirHockeyNet


class NetworkTest(unittest.TestCase):

    def test_shapes(self):
        velocity, puck = AirHockeyNet()(torch.rand(2, 3, 3, HEIGHT, WIDTH), torch.zeros(2, 4))
        self.assertEqual((velocity.shape, puck.shape), ((2, 2), (2, 4)))
        self.assertLessEqual(velocity.abs().max().item(), 1.0)


@unittest.skipUnless(os.path.exists(DEFAULT_TEACHER), "no teacher checkpoint on this computer")
class TeacherTest(unittest.TestCase):

    # Both mallets see the game from their own end, so a mirrored position must give a mirrored action
    def test_two_sides_are_mirror_images(self):
        teacher, env = Teacher(), AirHockeyMujoco()
        env.set_body("puck", (0.1, 0.2), (0.3, 1.0))
        env.set_body("robot", (-0.05, 0.5), (0.2, -0.1))
        mine = teacher.act(env, "robot")
        env.set_body("puck", (0.1, -0.2), (0.3, -1.0))
        env.set_body("opponent", (-0.05, -0.5), (0.2, 0.1))
        theirs = teacher.act(env, "opponent")
        np.testing.assert_allclose(theirs, mine * (1, -1), atol=1e-5)


if __name__ == "__main__":
    unittest.main()
