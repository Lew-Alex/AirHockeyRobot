"""The teacher: the PPO model trained in src/AI_SIm, reading the exact positions out of MuJoCo.

The 2D sim works in pixels with the robot at the top (small y). MuJoCo works in metres with the robot at +y, so y flips.
The observation itself is built by the 2D sim's own code, so it cannot drift apart from what the model was trained on.
"""

import os
import sys

import numpy as np
import torch

HERE = os.path.dirname(os.path.abspath(__file__))
AI_SIM = os.path.join(HERE, "..", "AI_SIm")
sys.path[:0] = [AI_SIM, os.path.join(HERE, "..", "mujoco_sim")]
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import simulation as sim2d
from env import PUCK_MAX_SPEED
from policy import ActorCritic

DECISION_STEPS = sim2d.ACTION_REPEAT   # the model picks a new action every 4th 60 Hz step (15 Hz)
DEFAULT_TEACHER = os.path.join(AI_SIM, "checkpoints", "saved", "calm_2026-12-31_winner.pt")


class Teacher:

    def __init__(self, path=DEFAULT_TEACHER):
        # Same puck speed scale as training (--puck_max_speed 1772)
        sim2d.PUCK_MAX_SPEED = sim2d.PUCK_SPEED_SCALE = PUCK_MAX_SPEED * sim2d.PIXELS_PER_METER
        self.env = sim2d.AirHockeyEnv(add_observation_noise=False)
        self.env.reset()
        self.policy = ActorCritic()
        self.policy.load_state_dict(torch.load(path, map_location="cpu"))

    # The velocity action in MuJoCo table axes, for "robot" or "opponent"
    def act(self, mujoco_env, side="robot"):
        def to_pixels(target, vector):
            target.update(sim2d.TABLE_RECT.centerx + vector[0] * sim2d.PIXELS_PER_METER,
                          sim2d.TABLE_RECT.centery - vector[1] * sim2d.PIXELS_PER_METER)

        def velocity_to_pixels(target, vector):
            target.update(vector[0] * sim2d.PIXELS_PER_METER, -vector[1] * sim2d.PIXELS_PER_METER)

        to_pixels(self.env.puck_position, mujoco_env.position("puck"))
        velocity_to_pixels(self.env.puck_velocity, mujoco_env.velocity("puck"))
        mine = ("robot", "robot") if side == "robot" else ("user", "opponent")
        to_pixels(getattr(self.env, mine[0] + "_position"), mujoco_env.position(mine[1]))
        velocity_to_pixels(getattr(self.env, mine[0] + "_velocity"), mujoco_env.velocity(mine[1]))

        observation = self.env.observation(side="robot" if side == "robot" else "user")
        with torch.no_grad():
            mean, _ = self.policy.actor(torch.tensor(observation, dtype=torch.float32))
        x, y = np.clip(mean.numpy(), -1.0, 1.0)
        # The opponent's view is mirrored already, which cancels the y flip
        return np.array([x, -y if side == "robot" else y])
