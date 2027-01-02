"""The end-to-end network: 3 camera frames + the mallet's own state -> the mallet's velocity.

The same small CNN looks at each frame and gives 32 (x, y) points. The MLP gets the points from all 3 frames, so it can
tell velocity from how they moved.
"""

import torch
from torch import nn

FRAMES = 3                 # latest + the last 2
WIDTH, HEIGHT = 320, 240
POINTS = 32


class SpatialSoftmax(nn.Module):
    """Turns each feature map into one (x, y) point, from -1 to 1."""

    def forward(self, maps):
        b, c, h, w = maps.shape
        weights = maps.flatten(2).softmax(-1).view(b, c, h, w)
        xs = torch.linspace(-1, 1, w, device=maps.device)
        ys = torch.linspace(-1, 1, h, device=maps.device)
        x = (weights.sum(2) * xs).sum(-1)
        y = (weights.sum(3) * ys).sum(-1)
        return torch.stack((x, y), dim=-1)          # (batch, points, 2)


class AirHockeyNet(nn.Module):

    def __init__(self):
        super().__init__()
        self.encoder = nn.Sequential(               # one RGB frame, 240x320
            nn.Conv2d(3, 32, 5, stride=2, padding=2), nn.ReLU(),     # 120x160
            nn.Conv2d(32, 64, 3, stride=2, padding=1), nn.ReLU(),    # 60x80
            nn.Conv2d(64, 64, 3, padding=1), nn.ReLU(),
            nn.Conv2d(64, POINTS, 3, padding=1),
            SpatialSoftmax(),
        )
        features = FRAMES * POINTS * 2
        self.policy = nn.Sequential(
            nn.Linear(features + 4, 256), nn.ReLU(),
            nn.Linear(256, 256), nn.ReLU(),
            nn.Linear(256, 2), nn.Tanh(),
        )
        self.puck_head = nn.Linear(features, 4)     # only to check what the CNN sees: puck x, y, vx, vy

    def forward(self, frames, mallet):
        # frames: (batch, 3, 3, 240, 320) from 0 to 1, oldest first. mallet: (batch, 4) = x, y, vx, vy (scaled)
        b = frames.shape[0]
        points = self.encoder(frames.flatten(0, 1))  # the same CNN for every frame
        seen = points.reshape(b, -1)
        velocity = self.policy(torch.cat((seen, mallet), dim=1))
        return velocity, self.puck_head(seen)
