"""The MuJoCo game as the network experiences it: delayed camera frames, a slightly different setup each round.

Used by collect.py (to make training data) and play.py (to test the trained network).
"""

from collections import deque

import numpy as np

import teacher as teacher_module   # also puts AI_SIm and mujoco_sim on the path
from env import CONTROL_HZ, HALF_LENGTH, HALF_WIDTH, MALLET_SPEED, PUCK_MAX_SPEED, AirHockeyMujoco
from model import FRAMES, HEIGHT, WIDTH
from view import scripted_action

import mujoco

CAMERA = "tripod"
CAMERA_DELAY_STEPS = (1, 2)      # 60 Hz steps, so 17 to 33 ms (the delay measured so far is about 15 to 35 ms)
DROPPED_FRAME_CHANCE = 0.05      # one gap between frames is twice as long
ROUND_SECONDS = 20


class World:

    def __init__(self, teacher, seed=0, randomize=True):
        self.env = AirHockeyMujoco(camera=CAMERA, width=WIDTH, height=HEIGHT, seed=seed)
        self.teacher = teacher
        self.rng = np.random.default_rng(seed)
        self.randomize = randomize
        model = self.env.model
        self.camera_id = model.camera(CAMERA).id
        self.base = {name: getattr(model, name).copy()
                     for name in ("cam_pos", "cam_quat", "cam_fovy", "light_diffuse", "mat_rgba", "geom_rgba")}
        self.scratch = mujoco.MjData(model)   # for drawing past moments without touching the game
        self.score = [0, 0]
        self.new_round()

    # A camera that is not placed quite the same, different light and slightly different colours
    def _vary_setup(self):
        model, rng = self.env.model, self.rng
        for name, value in self.base.items():
            getattr(model, name)[:] = value
        if not self.randomize:
            return
        model.cam_pos[self.camera_id] += rng.uniform(-0.03, 0.03, 3)
        quat = model.cam_quat[self.camera_id] + rng.uniform(-0.008, 0.008, 4)   # about 1 degree
        model.cam_quat[self.camera_id] = quat / np.linalg.norm(quat)
        model.cam_fovy[self.camera_id] *= rng.uniform(0.97, 1.03)
        model.light_diffuse[:] *= rng.uniform(0.5, 1.3)
        # Only the colours actually in use: changing a geom's own colour would override its material
        for colours, used in ((model.mat_rgba, slice(None)), (model.geom_rgba, model.geom_matid == -1)):
            picked = colours[used]
            picked[:, :3] = np.clip(picked[:, :3] * rng.uniform(0.85, 1.15, (len(picked), 3)), 0, 1)
            colours[used] = picked

    def new_round(self):
        env, rng = self.env, self.rng
        env.reset()
        self._vary_setup()
        self.opponent = rng.choice(("teacher", "script", "still"), p=(0.6, 0.3, 0.1))
        env.filtered = {"robot", "opponent"} if self.opponent == "teacher" else {"robot"}
        # Half the rounds start with the puck anywhere, moving any way, so the network sees more than serves
        if rng.random() < 0.5:
            angle, speed = rng.uniform(-np.pi, np.pi), rng.uniform(0.0, PUCK_MAX_SPEED)
            env.set_body("puck", (rng.uniform(-0.8, 0.8) * HALF_WIDTH, rng.uniform(-0.8, 0.8) * HALF_LENGTH),
                         (speed * np.cos(angle), speed * np.sin(angle)))
            env.set_body("robot", (rng.uniform(-0.8, 0.8) * HALF_WIDTH, rng.uniform(0.2, 0.85) * HALF_LENGTH))
        self.delay = int(rng.integers(CAMERA_DELAY_STEPS[0], CAMERA_DELAY_STEPS[1] + 1))
        self.states = deque(maxlen=CAMERA_DELAY_STEPS[1] + 2 * (FRAMES - 1) + 2)
        self.states.append(env.data.qpos.copy())
        self.steps = 0
        self.stalled = 0

    def _draw(self, qpos):
        env = self.env
        if env._renderer is None:
            env.model.vis.quality.offsamples = 4
            env.render()
            env._renderer.scene.flags[mujoco.mjtRndFlag.mjRND_SHADOW] = 0   # shadows cost half the frame time
        self.scratch.qpos[:] = qpos
        mujoco.mj_forward(env.model, self.scratch)
        env._renderer.update_scene(self.scratch, camera=CAMERA)
        return env._renderer.render().copy()

    def _draw_all(self, moments):
        return np.stack([self._draw(q) for q in moments])

    # What the network gets now: the frames (3, height, width, 3), the mallet state, and the puck in the newest frame
    def observe(self):
        gaps = [1] * (FRAMES - 1)
        if self.randomize and self.rng.random() < DROPPED_FRAME_CHANCE:
            gaps[int(self.rng.integers(FRAMES - 1))] = 2
        back = [self.delay]
        for gap in gaps:
            back.append(back[-1] + gap)
        # Before the game has run long enough, the oldest state is repeated
        moments = [self.states[-1 - min(b, len(self.states) - 1)] for b in reversed(back)]
        frames = self._draw_all(moments)

        noise = 0.002 if self.randomize else 0.0
        position = self.env.position("robot") + self.rng.normal(0.0, noise, 2)
        velocity = self.env.velocity("robot") + self.rng.normal(0.0, noise * 10, 2)
        mallet = np.concatenate((position / (HALF_WIDTH, HALF_LENGTH), velocity / MALLET_SPEED)).astype(np.float32)

        newest = moments[-1]
        puck_q = [q for q, _ in self.env.joints["puck"]]
        before = self.states[-1 - min(self.delay + 1, len(self.states) - 1)]
        puck = newest[puck_q]
        puck_velocity = (newest[puck_q] - before[puck_q]) * CONTROL_HZ
        target = np.concatenate((puck / (HALF_WIDTH, HALF_LENGTH), puck_velocity / PUCK_MAX_SPEED)).astype(np.float32)
        return frames, mallet, target

    def teacher_action(self):
        return self.teacher.act(self.env)

    # Holds the action for one decision (4 steps). Starts a new round by itself
    def step(self, action):
        env = self.env
        if self.opponent == "teacher":
            other = self.teacher.act(env, side="opponent")
        for _ in range(teacher_module.DECISION_STEPS):
            if self.opponent == "script":
                other = scripted_action(env, "opponent")
            elif self.opponent == "still":
                other = (0.0, 0.0)
            goal = env.step(action, other)
            self.states.append(env.data.qpos.copy())
            self.steps += 1
            self.stalled = self.stalled + 1 if np.linalg.norm(env.velocity("puck")) < 0.03 else 0
            if goal:
                self.score[0 if goal == 1 else 1] += 1
            if goal or self.stalled > 3 * CONTROL_HZ or self.steps >= ROUND_SECONDS * CONTROL_HZ:
                self.new_round()
                return goal
        return 0
