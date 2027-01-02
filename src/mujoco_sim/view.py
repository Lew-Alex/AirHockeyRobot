"""Watch the MuJoCo table, or save what its cameras see.

    python view.py              # 3D viewer, both mallets moved by a simple script
    python view.py --snapshot   # saves overhead.png and tripod.png to renders/
    python view.py --video      # saves renders/match.mp4 (needs ffmpeg on the PATH)

In the viewer, drag to orbit and use [ and ] to switch between the cameras.
"""

import argparse
import os
import time

import numpy as np

from env import CONTROL_HZ, HALF_LENGTH, HERE, AirHockeyMujoco


# Not a policy, only so something moves: guard the goal, and on its own half get behind the puck and drive through it
def scripted_action(env, body):
    side = 1.0 if body == "robot" else -1.0
    puck, velocity = env.position("puck"), env.velocity("puck")
    mallet = env.position(body)
    target = np.array([puck[0] * 0.8, side * (HALF_LENGTH - 0.13)])
    if puck[1] * side > 0.0 and velocity[1] * side < 0.8:
        # Aims at the other goal
        aim = np.array([0.0, -side * HALF_LENGTH]) - puck
        aim /= np.linalg.norm(aim)
        offset = puck - mallet
        lined_up = np.dot(offset, aim) > 0.0 and abs(aim[0] * offset[1] - aim[1] * offset[0]) < 0.04
        target = puck + 0.15 * aim if lined_up else puck - 0.09 * aim
    return np.clip((target - mallet) * 8.0, -0.6, 0.6)


# Plays itself for a while and saves it: three quarter view on the left, straight down on the right
def record(seconds, path):
    import subprocess

    main = AirHockeyMujoco(camera="side", width=960, height=720, seed=5)
    top = AirHockeyMujoco(camera="overhead", width=540, height=720)
    top.data = main.data   # both cameras look at the same game
    top.model = main.model
    command = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "1500x720",
               "-r", str(CONTROL_HZ // 2), "-i", "-", "-c:v", "libx264", "-crf", "22", "-pix_fmt", "yuv420p", path]
    goals = {1: 0, -1: 0}
    stalled = 0
    with subprocess.Popen(command, stdin=subprocess.PIPE) as ffmpeg:
        for step in range(seconds * CONTROL_HZ):
            goal = main.step(scripted_action(main, "robot"), scripted_action(main, "opponent"))
            stalled = stalled + 1 if np.linalg.norm(main.velocity("puck")) < 0.03 else 0
            if step % 2 == 0:
                ffmpeg.stdin.write(np.concatenate([main.render(), top.render()], axis=1).tobytes())
            if goal or stalled > 2 * CONTROL_HZ:
                if goal:
                    goals[goal] += 1
                main.reset()
                stalled = 0
    main.close()
    top.close()
    print(f"saved {path}, goals: robot {goals[1]}, opponent {goals[-1]}")


def snapshot():
    import pygame

    folder = os.path.join(HERE, "renders")
    os.makedirs(folder, exist_ok=True)
    for camera in ("overhead", "tripod"):
        width, height = (480, 640) if camera == "overhead" else (1280, 960)
        env = AirHockeyMujoco(camera=camera, width=width, height=height, seed=3)
        for _ in range(20):
            env.step(scripted_action(env, "robot"), scripted_action(env, "opponent"))
        path = os.path.join(folder, f"{camera}.png")
        pygame.image.save(pygame.surfarray.make_surface(env.render().swapaxes(0, 1)), path)
        print("saved", path)
        env.close()


def watch():
    import mujoco.viewer

    env = AirHockeyMujoco(seed=0)
    stalled = 0
    with mujoco.viewer.launch_passive(env.model, env.data) as viewer:
        while viewer.is_running():
            start = time.perf_counter()
            goal = env.step(scripted_action(env, "robot"), scripted_action(env, "opponent"))
            stalled = stalled + 1 if np.linalg.norm(env.velocity("puck")) < 0.03 else 0
            if goal or stalled > 2 * CONTROL_HZ:
                env.reset()
                stalled = 0
            viewer.sync()
            time.sleep(max(0.0, 1 / CONTROL_HZ - (time.perf_counter() - start)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--snapshot", action="store_true", help="Save camera images instead of opening the viewer")
    parser.add_argument("--video", action="store_true", help="Save a 25 s video instead of opening the viewer")
    args = parser.parse_args()
    if args.video:
        os.makedirs(os.path.join(HERE, "renders"), exist_ok=True)
        record(25, os.path.join(HERE, "renders", "match.mp4"))
    elif args.snapshot:
        snapshot()
    else:
        watch()
