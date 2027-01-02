"""Trains the network to copy the teacher from the saved camera data.

    python train.py --epochs 20
    python train.py --epochs 10 --resume checkpoints/last.pt    # after collecting more data

The last few files are held out and never trained on; their error is what tells you if it is learning.
"""

import argparse
import glob
import os
import time

import numpy as np
import torch
from torch.nn import functional as F

from model import AirHockeyNet

HERE = os.path.dirname(os.path.abspath(__file__))
PUCK_WEIGHT = 0.5    # how much the "where is the puck" side task counts
POOL = 4             # files held in memory and shuffled together (about 350 MB each)


# Camera-like variation, the same brightness and tint for all 3 frames of a sample, fresh noise per pixel
def augment(images):
    b = images.shape[0]
    shape = (b, 1, 1, 1, 1)
    contrast = torch.empty(shape, device=images.device).uniform_(0.7, 1.3)
    brightness = torch.empty(shape, device=images.device).uniform_(-0.15, 0.15)
    tint = torch.empty((b, 1, 3, 1, 1), device=images.device).uniform_(0.85, 1.15)
    images = ((images - 0.5) * contrast + 0.5 + brightness) * tint
    # A soft focus on about a third of the samples
    blurred = F.avg_pool2d(images.flatten(0, 2).unsqueeze(1), 3, 1, 1).view_as(images)
    images = torch.where(torch.rand(shape, device=images.device) < 0.3, blurred, images)
    noise = torch.empty(shape, device=images.device).uniform_(0.0, 0.04)
    return (images + torch.randn_like(images) * noise).clamp(0, 1)


# Batches from the files, a few files at a time
def batches(files, size, rng):
    files = list(rng.permutation(files))
    for i in range(0, len(files), POOL):
        loaded = [np.load(f) for f in files[i:i + POOL]]
        data = {key: np.concatenate([shard[key] for shard in loaded]) for key in loaded[0].files}
        order = rng.permutation(len(data["action"]))
        for j in range(0, len(order), size):
            pick = order[j:j + size]
            yield {key: torch.from_numpy(value[pick]) for key, value in data.items()}


def run(net, files, args, device, optimizer=None):
    net.train(optimizer is not None)
    totals, count = np.zeros(2), 0
    rng = np.random.default_rng(None if optimizer else 0)
    for number, batch in enumerate(batches(files, args.batch, rng), 1):
        images = batch["frames"].to(device).permute(0, 1, 4, 2, 3).float() / 255
        if optimizer:
            images = augment(images)
        with torch.set_grad_enabled(optimizer is not None):
            velocity, puck = net(images, batch["mallet"].to(device))
            action_loss = F.mse_loss(velocity, batch["action"].to(device))
            puck_loss = F.mse_loss(puck, batch["puck"].to(device))
        if optimizer:
            optimizer.zero_grad()
            (action_loss + PUCK_WEIGHT * puck_loss).backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 1.0)
            optimizer.step()
            # Saved during the pass too, so a crash (the Intel GPU can run out of memory) loses little
            if number % 200 == 0:
                torch.save({"model": net.state_dict(), "optimizer": optimizer.state_dict()},
                           os.path.join(args.out, "last.pt"))
        totals += np.array([action_loss.item(), puck_loss.item()]) * len(velocity)
        count += len(velocity)
    return totals / count


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--epochs", type=int, default=20)
    parser.add_argument("--batch", type=int, default=64)
    parser.add_argument("--minutes", type=float, default=None, help="stop after the epoch that passes this much time")
    parser.add_argument("--lr", type=float, default=3e-4)
    parser.add_argument("--data", default=os.path.join(HERE, "data"))
    parser.add_argument("--out", default=os.path.join(HERE, "checkpoints"))
    parser.add_argument("--resume", default=None)
    args = parser.parse_args()

    files = sorted(glob.glob(os.path.join(args.data, "shard_*.npz")))
    if len(files) < 2:
        raise SystemExit(f"Need at least 2 data files in {args.data}, run collect.py first")
    held_out = max(len(files) // 20, 1)
    # Held out from the same places each time: every 20th file
    test_files = files[::len(files) // held_out][:held_out]
    train_files = [f for f in files if f not in test_files]

    device = "cuda" if torch.cuda.is_available() else "xpu" if torch.xpu.is_available() else "cpu"  # xpu: Intel graphics
    net = AirHockeyNet().to(device)
    optimizer = torch.optim.Adam(net.parameters(), lr=args.lr)
    best = float("inf")
    if args.resume:
        saved = torch.load(args.resume, map_location="cpu")  # loading straight onto the Intel GPU ran it out of memory
        net.load_state_dict(saved["model"])
        optimizer.load_state_dict(saved["optimizer"])
    os.makedirs(args.out, exist_ok=True)
    print(f"{len(train_files)} files to train on, {len(test_files)} held out, on {device}")

    began = time.time()
    for epoch in range(1, args.epochs + 1):
        start = time.time()
        action, puck = run(net, train_files, args, device, optimizer)
        test_action, test_puck = run(net, test_files, args, device)
        print(f"epoch {epoch}: action error {action:.4f} (held out {test_action:.4f}), "
              f"puck error {puck:.4f} (held out {test_puck:.4f}), {time.time() - start:.0f} s", flush=True)
        saved = {"model": net.state_dict(), "optimizer": optimizer.state_dict()}
        torch.save(saved, os.path.join(args.out, "last.pt"))
        if test_action < best:
            best = test_action
            torch.save(saved, os.path.join(args.out, "best.pt"))
        if args.minutes and time.time() - began > args.minutes * 60:
            break


if __name__ == "__main__":
    main()
