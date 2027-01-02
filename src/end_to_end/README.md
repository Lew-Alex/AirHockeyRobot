# End-to-end network

Camera pixels in, mallet velocity out. The network learns in MuJoCo by copying the PPO model from `src/AI_SIm`, which
sees exact positions. Then it keeps learning by playing itself. **In the simulator the best network now wins about 78%
of goals against the PPO model. It has never run on a real camera or robot.**

| File | What it is |
|---|---|
| `model.py` | The network: one CNN run on each of 3 frames, spatial softmax, then an MLP with the mallet's position and velocity |
| `teacher.py` | Runs the PPO model on MuJoCo's exact state |
| `world.py` | The game as the network sees it: tripod camera, 17 to 33 ms delay, dropped frames, varied camera, light and colours |
| `collect.py` | Saves camera frames with the teacher's action |
| `train.py` | Trains the network on the saved data |
| `train_rl.py` | Improves the trained network with PPO by playing itself |
| `play.py` | Watch or score a trained network |

## Running it

From this folder, with `..\AI_SIm\.venv\Scripts\python.exe` as `python`:

```
python collect.py --samples 50000
python train.py --epochs 20
python play.py checkpoints/best.pt --score 100
```

Then the DAgger rounds, two or three times: the network drives, the teacher labels, and training continues on all the data.

```
python collect.py --samples 20000 --student checkpoints/last.pt
python train.py --epochs 10 --resume checkpoints/last.pt
```

Then reinforcement learning. Only the MLP after the CNN learns, and the critic sees exact positions. On an Intel graphics
chip use a virtual environment with PyTorch's XPU build, which makes the CNN much faster.

```
python train_rl.py --start checkpoints/best.pt --out checkpoints/rl --minutes 360
```

- `--teacher path.pt` picks the teacher. The default is the winner of the 40 m/s^2 run with bigger jitter and movement penalties.
- `puck error` in the training output is how well the CNN can tell where the puck is. If it stays high, fix the vision first.
- 50,000 samples take about 4 GB of disk. Training needs a graphics chip (NVIDIA, or Intel with the XPU build) to be practical.

## Not done yet

- While the other side has the puck it does not yet wait in the middle in front of its goal, despite a reward for it.
- The camera position, delay and frame rate are placeholders until the real camera and tripod are picked.
- Nothing models lens distortion, motion blur or a real background.
