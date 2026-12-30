# Air Hockey Robot

Vision-guided, reinforcement-learning-controlled air-hockey robot: camera-based puck tracking, a PPO policy trained in a custom physics simulator, and an ESP32 motion layer driving a two-motor belt gantry.

> **Project state:** the policy plays in simulation, puck tracking runs on real cameras, and the gantry has moved under test electronics. Vision, policy and motion are not yet integrated.

## Highlights

- **PPO implemented from scratch** in PyTorch: GAE(λ), clipped surrogate objective, minibatch updates and gradient clipping, with no RL library.
- **Custom simulator** in Pygame with drag, wall restitution, mallet collisions, mallet velocity and acceleration limits, and injected sensor noise.
- **Self-play** against a pool of past policy snapshots, mixed with scripted opponents and targeted practice drills.
- **On-device vision** on Android: GPU colour thresholding, a native C++ detector and homography-based table calibration.
- **Custom breakout PCB** for the ESP32, defined in code, with conditioned encoder and limit-switch inputs.

## System architecture

```text
┌────────┐   frames   ┌──────────────────────────────┐   USB    ┌────────┐  PWM/DIR  ┌─────────┐
│ Camera │ ─────────> │ Host computer                │ <──────> │ ESP32  │ ────────> │ Motor   │──> 2 × 24 V
└────────┘            │ detect → estimate → policy   │  serial  └────────┘           │ drivers │    775 motors
                      └──────────────────────────────┘              ▲                └─────────┘
                                                                    └── encoders · limit switches · e-stop sense
```

This is the target design. The stages are not yet integrated.

## Teleop and firmware

A Pygame GUI (`src/teleop`) drives the mallet over serial and logs commands and state to CSV. The ESP32 firmware (`src/firmware/teleop_esp32`) takes velocity or acceleration commands, limits speed, acceleration and travel, and stops if commands stop arriving. The firmware compiles and its limiter passes host tests, and the GUI has been used with a fake device only. **Neither has been run against a real ESP32 or motors.** See the [serial protocol](docs/serial-protocol.md).

## Reinforcement learning

### Problem formulation

| | |
|---|---|
| **Observation** (12-D) | Puck position and velocity, mallet position and velocity, predicted crossing position and time at two lines. No opponent state. |
| **Action** (2-D, continuous) | Target mallet velocity in [-1, 1]² |
| **Control rate** | 15 Hz (physics at 60 Hz, action repeat of 4) |
| **Policy** | Gaussian actor, 2 × 64 tanh layers, learned standard deviation with a floor of 0.2 |
| **Value function** | Separate 2 × 64 tanh critic |
| **Sim limits** | 54 in table, 3 m/s puck, 4 m/s and 20 m/s² mallet |

Mallet limits are simulation settings and are not yet calibrated against the hardware.

### Algorithm

```text
δ_t = r_t + γ·V(s_t+1) − V(s_t)
A_t = δ_t + γλ·A_t+1
L   = −E[ min(ρ_t·A_t, clip(ρ_t, 1−ε, 1+ε)·A_t) ] + c_v·(V(s_t) − R_t)²
```

`γ = 0.99`, `λ = 0.95`, `ε = 0.2`, `c_v = 0.5`, 2,048-step rollouts, 10 epochs, minibatches of 256, Adam.

### Training curriculum

Training time is split between full games (self-play and scripted opponents) and three drills:

| Drill | Skill targeted |
|---|---|
| Hard shot | Absorb a fast shot, then score |
| Puck behind | Recover a puck between the mallet and its own goal |
| Attack | Score on a defender from a slow puck |

Rewards are dominated by goals, with smaller shaping terms for shots on goal, control, bank shots and positioning, and penalties for jitter and crowding its own back wall.

### Results (simulation)

Best saved policy as of 2026-12-25, 100 rounds per scripted opponent:

| Opponent | passive | wanderer | goalie | attacker | chaser |
|---|---|---|---|---|---|
| Goals for–against | 75–20 | 93–7 | 77–16 | 56–35 | 27–57 |

**Known limitations:** it still loses to the chaser, controls only about 3 in 10 hard shots, and rarely beats a set defence.

## Repository layout

```text
.
├── docs/                   Architecture, hardware, PCB, perception, training
└── src/
    ├── AI_SIm/             Simulator, PPO trainer, run comparison
    ├── AndroidApp/         USB tracker and high-speed recorder
    ├── firmware/           ESP32 teleop firmware (PlatformIO)
    ├── teleop/             Teleop GUI and fake ESP32
    ├── perception/         Webcam tracker, latency tests, stream tools
    ├── test_pcb/           Breakout PCB, through-hole
    └── test_pcb_jlc/       SMD variant for JLCPCB assembly
```

## Getting started

### Simulation and training (`src/AI_SIm`)

```bash
pip install -r requirements.txt

# train
python ppo_trainer_v2.py --opponent mixed --self_play 0.5 --puck_max_speed 1772 --updates 1000 --out my_policy.pt

# play against the result with the mouse
python simulation.py --view_model my_policy_best.pt --puck_max_speed 1772
```

Trained weights are not committed. `compare_runs.py` trains several seeds in parallel; most of its presets resume from local checkpoints.

### Webcam tracker (`src/perception/prototype`)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 puck_tracker.py
python3 -m unittest discover -s tests
```

### Android

See [`src/AndroidApp/README.md`](src/AndroidApp/README.md).

### PCB (`src/test_pcb`)

Requires Prometheus, Java 17+ and Java 21 (FreeRouting).

```bash
prometheus board.py out/ --spec req.json --json
python3 tools/verify_nets.py
```

## Roadmap

1. Fabricate and bring up the breakout PCB.
2. Select motor drivers and power supply.
3. Tune and validate closed-loop velocity control.
4. Add Kalman state estimation with latency compensation.
5. Identify real dynamics, update the simulator, retrain and deploy.

## Documentation

[Architecture](docs/architecture.md) · [Hardware](docs/hardware.md) · [PCB](docs/pcb.md) · [PCB schematic guide](docs/pcb-schematic-guide.md) · [Serial protocol](docs/serial-protocol.md) · [Perception](docs/perception.md) · [Training plan](docs/training-plan.md) · [Model optimization course plan](docs/model-optimization-course-plan.md)
