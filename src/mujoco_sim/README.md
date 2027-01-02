# MuJoCo table

A 3D version of the table with cameras. The end-to-end network (camera image in, mallet velocity out) in
`../end_to_end` is trained in it.

The meshes are not made yet on a fresh copy. Build them from the Fusion 360 STEP exports first:

```bash
pip install -r requirements.txt
python convert_cad.py Main.step Puck_.step   # writes assets/, the big file takes several minutes
python view.py              # 3D viewer, [ and ] switch cameras
python view.py --snapshot   # camera images into renders/
python view.py --video      # renders/match.mp4, needs ffmpeg
python -m unittest test_env
```

| File | What it is |
|---|---|
| `convert_cad.py` | STEP to meshes, and splits the gantry into its fixed and moving parts |
| `table.xml` | The model: CAD meshes for the looks, simple shapes for collisions, three cameras |
| `env.py` | `AirHockeyMujoco`: `reset`, `step(action, opponent_action)`, `render` |
| `teleop.py` | Drive a mallet with the mouse or keys; `--ai` plays the PPO model, `--e2e` the camera network |
| `view.py` | Viewer, snapshots and video, with a simple script moving the mallets |

## Not real yet

- **Goals:** the CAD has no openings, so the 0.25 m goal width is a guess.
- **Puck and mallet mass, bounce and drag** are guesses. No friction or spin.
- **Gantry:** it moves as the CAD shows, but motors and belts are not modelled. The mallet follows velocity commands
  with an acceleration limit, using the 2D sim's speed and acceleration.
- **Cameras** have guessed positions, with no lens distortion, motion blur, noise or delay.
- **The 2D sim** (`src/AI_SIm`) uses the same table, puck and mallet sizes, but simpler physics.
