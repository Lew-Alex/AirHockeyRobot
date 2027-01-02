"""Makes training data: plays in MuJoCo and saves what the camera saw next to what the teacher would do.

    python collect.py --samples 50000                                   # the teacher drives
    python collect.py --samples 20000 --student checkpoints/last.pt     # the network drives, the teacher still labels

The second kind is DAgger: it shows the network the situations its own mistakes lead to.
"""

import argparse
import glob
import os
import time

import numpy as np
import torch

from teacher import DEFAULT_TEACHER, HERE, Teacher
from model import AirHockeyNet
from world import World

SHARD = 500   # samples per file
TEACHER_NOISE = 0.15   # added to the driving action (not the label), so the data covers more than the perfect path


def student_action(net, frames, mallet, device):
    with torch.no_grad():
        images = torch.from_numpy(frames).to(device).permute(0, 3, 1, 2).float().unsqueeze(0) / 255
        velocity, _ = net(images, torch.from_numpy(mallet).to(device).unsqueeze(0))
    return velocity[0].cpu().numpy()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--samples", type=int, default=50_000)
    parser.add_argument("--teacher", default=DEFAULT_TEACHER)
    parser.add_argument("--student", default=None, help="let this network drive instead of the teacher")
    parser.add_argument("--out", default=os.path.join(HERE, "data"))
    parser.add_argument("--seed", type=int, default=None, help="default: different every run")
    args = parser.parse_args()

    seed = int(time.time()) if args.seed is None else args.seed
    os.makedirs(args.out, exist_ok=True)
    world = World(Teacher(args.teacher), seed=seed)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    net = None
    if args.student:
        net = AirHockeyNet().to(device)
        net.load_state_dict(torch.load(args.student, map_location=device)["model"])
        net.eval()

    number = len(glob.glob(os.path.join(args.out, "shard_*.npz")))
    shard = {key: [] for key in ("frames", "mallet", "puck", "action")}
    start = time.time()
    for done in range(1, args.samples + 1):
        frames, mallet, puck = world.observe()
        label = world.teacher_action()
        if net is None:
            action = label + world.rng.normal(0.0, TEACHER_NOISE, 2)
        else:
            action = student_action(net, frames, mallet, device)
        for key, value in zip(shard, (frames, mallet, puck, label.astype(np.float32))):
            shard[key].append(value)
        world.step(action)

        if len(shard["action"]) == SHARD or done == args.samples:
            path = os.path.join(args.out, f"shard_{number:05d}.npz")
            np.savez_compressed(path, **{key: np.stack(values) for key, values in shard.items()})
            number += 1
            shard = {key: [] for key in shard}
            print(f"{done}/{args.samples} samples, {done / (time.time() - start):.0f} per second, "
                  f"score {world.score[0]}-{world.score[1]}", flush=True)


if __name__ == "__main__":
    main()
