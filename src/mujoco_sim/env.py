"""The MuJoCo table as a small environment: move the mallets, read goals, get camera images.

No rewards or training yet. See table.xml for the model and its axes.
"""

import os

import mujoco
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))

# Sizes read from the CAD (table.xml has the same). The goal width is a guess, the CAD has no openings.
# src/AI_SIm uses the same sizes
HALF_WIDTH = 0.3307
HALF_LENGTH = 0.6858
CORNER_RADIUS = 0.09
HALF_GOAL = 0.125
PUCK_RADIUS = 0.03
MALLET_RADIUS = 0.03
# The speeds and limits below are the same as in src/AI_SIm/simulation.py
PUCK_MAX_SPEED = 3.0
PUCK_DRAG = 0.054            # m/s^2
MALLET_SPEED = 4.0           # m/s
MALLET_ACCELERATION = 40.0   # m/s^2
ACTION_SMOOTHING_MS = 50.0   # filter on a trained model's commands, the one it trained with. Only for bodies in self.filtered
BACK_MARGIN = 0.0686         # mallet centre stays this far from its own end (5% of the table length)

# The camera and control rate. 60 Hz is a placeholder until the real camera is picked
CONTROL_HZ = 60


class AirHockeyMujoco:

    def __init__(self, camera="overhead", width=240, height=320, seed=None):
        self.model = mujoco.MjModel.from_xml_path(os.path.join(HERE, "table.xml"))
        self.data = mujoco.MjData(self.model)
        self.camera = camera
        self.width = width
        self.height = height
        self.rng = np.random.default_rng(seed)
        self.substeps = round(1 / (CONTROL_HZ * self.model.opt.timestep))
        self._renderer = None   # made on first use, so physics alone needs no graphics
        self.filtered = set()   # mallets a trained model is driving, their commands go through the filter

        # Where each joint sits in qpos / qvel
        def address(name):
            joint = self.model.joint(name)
            return joint.qposadr[0], joint.dofadr[0]

        self.joints = {body: [address(f"{body}_x"), address(f"{body}_y")] for body in ("puck", "robot", "opponent")}
        self.reset()

    def position(self, body):
        return np.array([self.data.qpos[q] for q, _ in self.joints[body]])

    def velocity(self, body):
        return np.array([self.data.qvel[v] for _, v in self.joints[body]])

    def set_body(self, body, position, velocity=(0.0, 0.0)):
        for (q, v), p, s in zip(self.joints[body], position, velocity):
            self.data.qpos[q] = p
            self.data.qvel[v] = s

    # Mallets go home, the puck is served from the centre line area toward a random end
    def reset(self, seed=None):
        if seed is not None:
            self.rng = np.random.default_rng(seed)
        mujoco.mj_resetData(self.model, self.data)
        self.smoothed = {"robot": np.zeros(2), "opponent": np.zeros(2)}

        angle = self.rng.uniform(-0.9, 0.9)   # radians from straight along the table
        speed = self.rng.uniform(0.5, 1.5)
        direction = self.rng.choice((-1.0, 1.0))
        self.set_body("puck", (self.rng.uniform(-0.2, 0.2), 0.0),
                      (speed * np.sin(angle), direction * speed * np.cos(angle)))
        self.set_body("robot", (0.0, HALF_LENGTH - 0.15))
        self.set_body("opponent", (0.0, -HALF_LENGTH + 0.15))
        mujoco.mj_forward(self.model, self.data)

    # Moves one mallet toward a commanded velocity, with the acceleration limit, keeping it on its half
    def _drive(self, body, command, dt):
        velocity = self.velocity(body)
        change = command - velocity
        size = np.linalg.norm(change)
        if size > MALLET_ACCELERATION * dt:
            change *= MALLET_ACCELERATION * dt / size
        velocity += change

        side = 1.0 if body == "robot" else -1.0
        position = self.position(body)
        # Its half, as limits on |y| so both mallets use the same numbers
        low = np.array([-HALF_WIDTH + MALLET_RADIUS, MALLET_RADIUS])
        high = np.array([HALF_WIDTH - MALLET_RADIUS, HALF_LENGTH - max(MALLET_RADIUS, BACK_MARGIN)])
        mirrored = np.array([position[0], position[1] * side])
        mirrored_velocity = np.array([velocity[0], velocity[1] * side])
        next_position = mirrored + mirrored_velocity * dt
        clipped = np.clip(next_position, low, high)
        # Stops that axis at a limit: the velocity only takes it as far as the limit
        mirrored_velocity = np.where(clipped != next_position, (clipped - mirrored) / dt, mirrored_velocity)
        velocity = np.array([mirrored_velocity[0], mirrored_velocity[1] * side])

        # Rounded corners: pulls it back onto the arc and removes the speed into the wall, so it can slide along
        inner = np.array([HALF_WIDTH - CORNER_RADIUS, HALF_LENGTH - CORNER_RADIUS])
        offset = position - np.clip(position, -inner, inner)
        distance = np.linalg.norm(offset)
        if np.all(offset != 0) and distance > CORNER_RADIUS - MALLET_RADIUS:
            normal = offset / distance
            position = position - normal * (distance - (CORNER_RADIUS - MALLET_RADIUS))
            velocity -= max(velocity @ normal, 0.0) * normal
        self.set_body(body, position, velocity)

    def _slow_puck(self, dt):
        velocity = self.velocity("puck")
        speed = np.linalg.norm(velocity)
        if speed > 0:
            velocity *= min(max(speed - PUCK_DRAG * dt, 0.0), PUCK_MAX_SPEED) / speed
            for (_, v), s in zip(self.joints["puck"], velocity):
                self.data.qvel[v] = s

    # +1 the robot scored (puck in the -y goal), -1 the opponent scored, 0 neither
    def goal(self):
        x, y = self.position("puck")
        if abs(x) >= HALF_GOAL or abs(y) + PUCK_RADIUS <= HALF_LENGTH:
            return 0
        return 1 if y < 0 else -1

    # One control step (1 / CONTROL_HZ s). Actions are mallet velocities in [-1, 1], in table axes (x, y)
    def step(self, action, opponent_action=(0.0, 0.0)):
        commands = {}
        for body, raw in (("robot", action), ("opponent", opponent_action)):
            command = np.clip(np.asarray(raw, dtype=float), -1.0, 1.0)
            command /= max(np.linalg.norm(command), 1.0)
            if body in self.filtered:
                self.smoothed[body] += (command - self.smoothed[body]) * (1 - np.exp(-1000 / CONTROL_HZ / ACTION_SMOOTHING_MS))
                command = self.smoothed[body].copy()
            else:
                self.smoothed[body] = command.copy()
            commands[body] = command * MALLET_SPEED

        # The mallet commands, drag and goal check run every 4th physics step (1 ms): Python is the slow part
        for done in range(0, self.substeps, 4):
            steps = min(4, self.substeps - done)
            dt = steps * self.model.opt.timestep
            for body, command in commands.items():
                self._drive(body, command, dt)
            self._slow_puck(dt)
            mujoco.mj_step(self.model, self.data, nstep=steps)
            scored = self.goal()
            if scored:
                return scored
        return 0

    # The camera image as height x width x 3, uint8
    def render(self):
        if self._renderer is None:
            self._renderer = mujoco.Renderer(self.model, height=self.height, width=self.width)
        mujoco.mj_forward(self.model, self.data)
        self._renderer.update_scene(self.data, camera=self.camera)
        return self._renderer.render()

    def close(self):
        if self._renderer is not None:
            self._renderer.close()
            self._renderer = None
