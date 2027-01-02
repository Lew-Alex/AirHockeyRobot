"""Drive the robot's mallet in the MuJoCo table yourself. The red mallet is moved by the script in view.py.

    python teleop.py
    python teleop.py --ai               # play the red mallet against the trained model (src/AI_SIm)
    python teleop.py --ai model.pt
    python teleop.py --e2e              # play against the camera network (src/end_to_end)

Mouse            the mallet goes to where you point on the table
WASD / arrows    drive it instead (as seen on screen); move the mouse to go back to pointing
C                switch between the tripod and overhead cameras (without --ai)
R                new puck        Esc   quit
Space            with --ai: start, or pause
P                with --ai: let the model play red too, or take it back

With --ai you see the table from your own end.
"""

import argparse
import ctypes
import math
import os
import sys

import mujoco
import numpy as np
import pygame

from env import CONTROL_HZ, HALF_LENGTH, HALF_WIDTH, MALLET_ACCELERATION, MALLET_SPEED, AirHockeyMujoco
from view import scripted_action

# camera: window size
VIEWS = {"tripod": (800, 600), "overhead": (540, 720)}
PLAYER_VIEW = (1240, 1080)   # window when playing the model, at most 1280 each way (offwidth in table.xml)
PLAYER_SIZE = list(PLAYER_VIEW)
KEY_SPEED = 0.4   # fraction of top speed


# The point on the playing surface under a window pixel
def table_point(env, pixel):
    camera = env.model.camera(env.camera)
    position = env.data.cam_xpos[camera.id]
    axes = env.data.cam_xmat[camera.id].reshape(3, 3)   # columns: image right, image up, backwards
    focal = (env.height / 2) / math.tan(math.radians(float(camera.fovy[0])) / 2)
    ray = axes @ np.array([(pixel[0] - env.width / 2) / focal, -(pixel[1] - env.height / 2) / focal, -1.0])
    return (position - ray * position[2] / ray[2])[:2]


# Velocity action that takes the mallet to a point, slowing down in time to stop there
def go_to(env, target, body="robot"):
    offset = target - env.position(body)
    distance = np.linalg.norm(offset)
    if distance < 0.002:
        return np.zeros(2)
    speed = min(MALLET_SPEED, 20.0 * distance, math.sqrt(2 * 0.7 * MALLET_ACCELERATION * distance))
    return offset / distance * speed / MALLET_SPEED


def key_action(env, keys):
    right = (keys[pygame.K_d] or keys[pygame.K_RIGHT]) - (keys[pygame.K_a] or keys[pygame.K_LEFT])
    up = (keys[pygame.K_w] or keys[pygame.K_UP]) - (keys[pygame.K_s] or keys[pygame.K_DOWN])
    if not right and not up:
        return np.zeros(2)
    # "Right" and "up" on screen, turned into table directions for the current camera
    centre = np.array([env.width / 2, env.height / 2])
    direction = table_point(env, centre + (20 * right, -20 * up)) - table_point(env, centre)
    return direction / np.linalg.norm(direction) * KEY_SPEED


# The trained model, reading the exact positions (the camera-based network is in src/end_to_end)
def load_model(path):
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "end_to_end"))
    from teacher import DECISION_STEPS, DEFAULT_TEACHER, Teacher
    return Teacher(path or DEFAULT_TEACHER), DECISION_STEPS


# Draws straight into the window. Copying each picture back from the graphics card (mujoco.Renderer) was too slow
class Window:

    def __init__(self, env, size):
        pygame.display.set_mode(size, pygame.OPENGL | pygame.DOUBLEBUF, vsync=0)
        self.size = size
        env.model.vis.quality.offsamples = 4   # smoothing for the camera network's frames, as in training
        self.context = mujoco.MjrContext(env.model, mujoco.mjtFontScale.mjFONTSCALE_150)
        self.scene = mujoco.MjvScene(env.model, maxgeom=1000)
        # No shadows: drawing has to keep up with the game
        self.scene.flags[mujoco.mjtRndFlag.mjRND_SHADOW] = 0
        self.option = mujoco.MjvOption()

    def _draw(self, model, data, camera, viewport):
        view = mujoco.MjvCamera()
        view.type = mujoco.mjtCamera.mjCAMERA_FIXED
        view.fixedcamid = model.camera(camera).id
        mujoco.mjv_updateScene(model, data, self.option, None, view, mujoco.mjtCatBit.mjCAT_ALL, self.scene)
        mujoco.mjr_render(viewport, self.scene, self.context)

    def show(self, env, label, message=None):
        mujoco.mj_forward(env.model, env.data)   # also updates the camera pose used by table_point
        mujoco.mjr_setBuffer(mujoco.mjtFramebuffer.mjFB_WINDOW, self.context)
        width, height = self.size
        whole = mujoco.MjrRect(0, 0, width, height)
        self._draw(env.model, env.data, env.camera, whole)
        mujoco.mjr_overlay(mujoco.mjtFont.mjFONT_NORMAL, mujoco.mjtGridPos.mjGRID_TOPLEFT, whole, label, "",
                           self.context)
        if message:
            box = mujoco.MjrRect(width // 2 - 180, height // 2 - 25, 360, 50)
            mujoco.mjr_label(box, mujoco.mjtFont.mjFONT_NORMAL, message, 0, 0, 0, 0.7, 1, 1, 0, self.context)
        pygame.display.flip()

    # Several moments as the tripod camera sees them, stacked in one hidden picture so there is only one copy back
    def frames(self, model, scratch, moments, width, height):
        mujoco.mjr_setBuffer(mujoco.mjtFramebuffer.mjFB_OFFSCREEN, self.context)
        for i, qpos in enumerate(moments):
            scratch.qpos[:] = qpos
            mujoco.mj_forward(model, scratch)
            self._draw(model, scratch, "tripod", mujoco.MjrRect(0, i * height, width, height))
        pixels = np.empty((height * len(moments), width, 3), dtype=np.uint8)
        mujoco.mjr_readPixels(pixels, None, mujoco.MjrRect(0, 0, width, height * len(moments)), self.context)
        # Rows come back bottom up
        return np.stack([pixels[i * height:(i + 1) * height][::-1] for i in range(len(moments))])


# The camera network. It sees only rendered tripod frames and its own mallet's state
class CameraNet:

    def __init__(self, path, teacher, env, window):
        import torch
        from collect import student_action
        from model import HEIGHT, WIDTH, AirHockeyNet
        from world import World
        default = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "end_to_end", "checkpoints", "best.pt")
        self.net = AirHockeyNet()
        self.net.load_state_dict(torch.load(path or default, map_location="cpu")["model"])
        # The Intel graphics chip, if this Python's PyTorch can use it (src/end_to_end/.venv)
        self.device = "xpu" if torch.xpu.is_available() else "cpu"
        self.net.to(self.device).eval()
        self.run = student_action
        # Frames are drawn the way they were in training (same camera, size and delay), but of this game
        self.world = World(teacher, randomize=False)
        self.world.env.model, self.world.env.data = env.model, env.data
        self.world.scratch = mujoco.MjData(env.model)
        self.world._draw_all = lambda moments: window.frames(env.model, self.world.scratch, moments, WIDTH, HEIGHT)
        self.restart()

    # Forget the frames of the last round
    def restart(self):
        self.world.states.clear()
        self.remember()

    # Call after every sim step
    def remember(self):
        self.world.states.append(self.world.env.data.qpos.copy())

    def act(self):
        frames, mallet, _ = self.world.observe()
        return self.run(self.net, frames, mallet, self.device)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ai", nargs="?", const="", default=None, help="let the trained model play (optionally a .pt file)")
    parser.add_argument("--e2e", nargs="?", const="", default=None, help="play the camera network (optionally a .pt file)")
    args = parser.parse_args()
    # With --e2e the PPO model is still loaded, to play red when you press P
    with_model = args.ai is not None or args.e2e is not None
    ai, decision_steps = load_model(args.ai) if with_model else (None, 1)
    playing = True   # whether you have a mallet: the robot without --ai, the red one with it
    paused = ai is not None   # wait until the player is ready
    steps = 0

    if sys.platform == "win32":
        # Without this Windows display scaling stretches the window past the screen
        ctypes.windll.user32.SetProcessDPIAware()
    pygame.init()
    names = list(VIEWS)
    view = 0

    def open_view(env=None):
        width, height = PLAYER_SIZE if ai else VIEWS[names[view]]
        new = AirHockeyMujoco(camera="player" if ai else names[view], width=width, height=height, seed=0)
        if env is not None:   # keep the same game when switching cameras
            new.data, new.model = env.data, env.model
        return new, Window(new, (width, height))

    if ai:
        # Shrinks to fit a smaller screen, leaving room for the title bar and taskbar
        width, height = PLAYER_VIEW
        screen_width, screen_height = pygame.display.get_desktop_sizes()[0]
        scale = min(1.0, screen_width / width, (screen_height - 110) / height)
        PLAYER_SIZE[:] = int(width * scale), int(height * scale)
        os.environ["SDL_VIDEO_WINDOW_POS"] = f"{(screen_width - PLAYER_SIZE[0]) // 2},35"

    env, window = open_view()
    net = CameraNet(args.e2e, ai, env, window) if args.e2e is not None else None
    pygame.display.set_caption("MuJoCo teleop: mouse or WASD, R new puck" + (", Space start" if ai else ", C camera"))
    clock = pygame.time.Clock()
    score = [0, 0]
    use_mouse = True
    stalled = 0
    owed = 0.0   # sim steps still to run, so the game keeps real time if drawing is slow

    running = True
    while running:
        owed = min(owed + clock.tick(CONTROL_HZ) / 1000 * CONTROL_HZ, 6.0)
        for event in pygame.event.get():
            if event.type == pygame.QUIT or (event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE):
                running = False
            elif event.type == pygame.MOUSEMOTION:
                use_mouse = True
            elif event.type == pygame.KEYDOWN and event.key == pygame.K_c and not ai:
                view = (view + 1) % len(names)
                env, window = open_view(env)
            elif event.type == pygame.KEYDOWN and event.key == pygame.K_r:
                env.reset()
                if net:
                    net.restart()
            elif event.type == pygame.KEYDOWN and event.key == pygame.K_SPACE and ai:
                paused = not paused
            elif event.type == pygame.KEYDOWN and event.key == pygame.K_p and ai:
                playing = not playing
        keys = pygame.key.get_pressed()
        if any(keys[k] for k in (pygame.K_w, pygame.K_a, pygame.K_s, pygame.K_d,
                                 pygame.K_UP, pygame.K_DOWN, pygame.K_LEFT, pygame.K_RIGHT)):
            use_mouse = False

        mujoco.mj_forward(env.model, env.data)   # updates the camera pose used by table_point
        if paused:
            owed = 0.0
        mine = "opponent" if ai else "robot"
        limits = ((-HALF_WIDTH, -HALF_LENGTH), (HALF_WIDTH, 0.0)) if ai else ((-HALF_WIDTH, 0.0), (HALF_WIDTH, HALF_LENGTH))
        target = np.clip(table_point(env, pygame.mouse.get_pos()), *limits)
        while owed >= 1.0:
            owed -= 1.0
            if playing:
                yours = go_to(env, target, mine) if use_mouse else key_action(env, keys)
            env.filtered = ({"robot"} if playing else {"robot", "opponent"}) if ai else set()
            if ai:
                # The model picks a new action 15 times a second, as in training
                if steps % decision_steps == 0:
                    robot_action = net.act() if net else ai.act(env)
                    red_action = ai.act(env, side="opponent")
                steps += 1
                goal = env.step(robot_action, yours if playing else red_action)
                if net:
                    net.remember()
            else:
                goal = env.step(yours, scripted_action(env, "opponent"))
            stalled = stalled + 1 if np.linalg.norm(env.velocity("puck")) < 0.03 else 0
            if goal:
                score[0 if goal == 1 else 1] += 1
            # A puck that died gets served again
            if goal or stalled > 4 * CONTROL_HZ:
                env.reset()
                stalled = 0
                if net:
                    net.restart()

        message = None
        if ai:
            label = f"Model {score[0]}   {'You' if playing else 'Model'} {score[1]}   (P: {'watch' if playing else 'play red'})"
            if paused:
                message = "Press Space when ready"
        else:
            label = f"You {score[0]}   Script {score[1]}"
        window.show(env, label, message)

    env.close()
    pygame.quit()


if __name__ == "__main__":
    main()
