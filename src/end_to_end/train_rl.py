"""Reinforcement learning (PPO) for the camera network, by playing itself. Starts from a network trained by train.py.

    .venv\\Scripts\\python.exe train_rl.py --start checkpoints/best.pt --minutes 360

The CNN stays frozen, only the MLP after it learns. That keeps what it knows about finding the puck, and the update
only needs the CNN's points, so it is quick on the CPU. The critic sees the exact positions (it is only used
in training), the part that drives sees only the camera.

Both sides are the same network. The far player's view is made by drawing the game mirrored from the same tripod, so
it sees exactly what it is used to. Some rounds are against an older copy of itself, or the PPO model from src/AI_SIm.
Every few updates it plays the PPO model only, without exploring: that score is the one that counts.
"""

import argparse
import multiprocessing as mp
import os
import time
from collections import deque

import numpy as np
import torch
from torch import nn
from torch.distributions import Normal

from model import FRAMES, HEIGHT, WIDTH, AirHockeyNet

HERE = os.path.dirname(os.path.abspath(__file__))

GAMMA, LAMBDA, CLIP = 0.95, 0.95, 0.2     # goals can only be seen coming under a second ahead, so a short horizon
ACTOR_LR, CRITIC_LR = 1e-4, 1e-3
EPOCHS, MINIBATCH = 8, 2048
START_STD, MIN_STD = 0.15, 0.1
CRITIC_WARMUP = 2          # updates where only the critic learns, so a random critic cannot wreck the copied actor
OPPONENTS = (("self", "older", "teacher"), (0.75, 0.25, 0.0))   # only itself; the PPO model is just for testing
ROUNDS = (("shot", "anywhere", "serve"), (0.3, 0.35, 0.35))  # how a round starts, "shot" is hard and at a goal

# Rewards, from src/AI_SIm (the "calm" run), plus HOME and SAVE. Per 60 Hz step unless it is an event
GOAL, CONCEDED, BANK_GOAL = 10.0, -10.0, 5.0
HIT_DIRECTION, HIT_BACKWARD = 0.20, -0.75
SHOT_ON_GOAL, BANK_SHOT = 0.5, 0.1
CONTROL, CONTROL_MIN_SPEED, CONTROL_MAX_SPEED_AFTER = 1.5, 0.4, 0.3   # speeds as a fraction of the puck's top speed
FAST_RETURN = 0.25
APPROACH = 0.74            # per metre closer to a puck on our half
COME_OUT, PUCK_BEHIND, DEEP = 0.002, -0.001, -0.02
# While the other side has the puck, wait in the middle, HOME_BACK metres in front of the own goal
HOME, HOME_BACK, HOME_REACH = 0.006, 0.20, 0.5
SAVE = 0.7                 # turning away a puck that was going in. Less than HIT_BACKWARD costs, so it cannot be farmed
MOVE, JITTER = -0.01, -0.06


def make_critic():
    return nn.Sequential(nn.Linear(12, 128), nn.Tanh(), nn.Linear(128, 128), nn.Tanh(), nn.Linear(128, 1))


# ---------------------------------------------------------------- the game, run inside each worker process

class Game:

    def __init__(self, seed, model_state, teacher_path):
        import mujoco
        from teacher import DECISION_STEPS, Teacher
        import env as mj
        from world import CAMERA, World

        self.mujoco, self.mj, self.decision_steps = mujoco, mj, DECISION_STEPS
        self.env = mj.AirHockeyMujoco(camera=CAMERA, width=WIDTH, height=HEIGHT, seed=seed)
        self.rng = np.random.default_rng(seed)
        self.teacher = Teacher(teacher_path)
        self.net = AirHockeyNet()
        self.net.load_state_dict(model_state)
        self.net.eval()
        # The CNN is over 20 times faster on the Intel graphics chip (run with .venv). The small MLP stays on the CPU
        self.device = "xpu" if torch.xpu.is_available() else "cpu"
        self.net.encoder.to(self.device)

        model = self.env.model
        # What world.World needs to vary the camera, light and colours the same way as in training
        self.vary = World._vary_setup
        self.randomize = True
        self.camera_id = model.camera(CAMERA).id
        self.base = {name: getattr(model, name).copy()
                     for name in ("cam_pos", "cam_quat", "cam_fovy", "light_diffuse", "mat_rgba", "geom_rgba")}

        # One hidden picture tall enough for both players' frames, so they come back from the graphics chip in one go
        model.vis.quality.offsamples = 4
        model.vis.global_.offheight = max(model.vis.global_.offheight, 2 * FRAMES * HEIGHT)
        self.gl = mujoco.GLContext(WIDTH, 2 * FRAMES * HEIGHT)
        self.gl.make_current()
        self.context = mujoco.MjrContext(model, mujoco.mjtFontScale.mjFONTSCALE_100)
        mujoco.mjr_setBuffer(mujoco.mjtFramebuffer.mjFB_OFFSCREEN, self.context)
        self.scene = mujoco.MjvScene(model, maxgeom=1000)
        self.scene.flags[mujoco.mjtRndFlag.mjRND_SHADOW] = 0
        self.option = mujoco.MjvOption()
        self.view = mujoco.MjvCamera()
        self.view.type = mujoco.mjtCamera.mjCAMERA_FIXED
        self.view.fixedcamid = self.camera_id
        self.scratch = mujoco.MjData(model)

        # Notes the closest each mallet gets to the puck during a step, to tell when it was hit
        slow = self.env._slow_puck

        def slow_and_watch(dt):
            puck = self.env.position("puck")
            for body in self.closest:
                self.closest[body] = min(self.closest[body], np.linalg.norm(self.env.position(body) - puck))
            slow(dt)

        self.env._slow_puck = slow_and_watch
        self.closest = {"robot": 9.0, "opponent": 9.0}
        self.older = []

    # The same moment seen from the far end: everything turned half way round, the mallets swapped
    def mirrored(self, qpos):
        out = qpos.copy()
        joints = self.env.joints
        for mine, theirs in (("puck", "puck"), ("robot", "opponent"), ("opponent", "robot")):
            for (to, _), (source, _) in zip(joints[mine], joints[theirs]):
                out[to] = -qpos[source]
        return out

    def new_round(self):
        env, rng, mj = self.env, self.rng, self.mj
        env.reset()
        self.vary(self)
        kind = rng.choice(OPPONENTS[0], p=OPPONENTS[1])
        self.opponent = "self" if kind == "older" and not self.older else kind
        if self.opponent == "older":
            self.old_policy = self.older[rng.integers(len(self.older))]
        env.filtered = {"robot", "opponent"}
        start = rng.choice(ROUNDS[0], p=ROUNDS[1])
        if start == "shot":   # from one half, fast, into the other end's goal, with both mallets out of place
            end = rng.choice((-1.0, 1.0))
            x, y = rng.uniform(-0.8, 0.8) * mj.HALF_WIDTH, -end * rng.uniform(0.1, 0.7) * mj.HALF_LENGTH
            aim = np.array((rng.uniform(-0.8, 0.8) * mj.HALF_GOAL - x, end * mj.HALF_LENGTH - y))
            env.set_body("puck", (x, y), rng.uniform(0.5, 1.0) * mj.PUCK_MAX_SPEED * aim / np.linalg.norm(aim))
            for body, half in (("robot", 1.0), ("opponent", -1.0)):
                env.set_body(body, (rng.uniform(-0.7, 0.7) * mj.HALF_WIDTH, half * rng.uniform(0.25, 0.85) * mj.HALF_LENGTH))
        elif start == "anywhere":   # puck anywhere, moving any way
            angle, speed = rng.uniform(-np.pi, np.pi), rng.uniform(0.0, mj.PUCK_MAX_SPEED)
            env.set_body("puck", (rng.uniform(-0.8, 0.8) * mj.HALF_WIDTH, rng.uniform(-0.8, 0.8) * mj.HALF_LENGTH),
                         (speed * np.cos(angle), speed * np.sin(angle)))
        self.delay = int(rng.integers(1, 3))   # camera delay in 60 Hz steps, as in world.py
        self.states = deque(maxlen=12)
        self.states.append(env.data.qpos.copy())
        self.steps = self.stalled = 0
        self.previous = {"robot": np.zeros(2), "opponent": np.zeros(2)}
        self.hitting = {"robot": False, "opponent": False}
        self.banked = {"robot": False, "opponent": False}   # did the puck hit a side wall since this side's touch
        self.last_touch = None

    # The frames for each of the sides, drawn together. Returns (sides, FRAMES, height, width, 3)
    def frames(self, sides):
        mujoco = self.mujoco
        gap = [1] * (FRAMES - 1)
        if self.rng.random() < 0.05:   # a dropped frame
            gap[int(self.rng.integers(FRAMES - 1))] = 2
        back = [self.delay]
        for g in gap:
            back.append(back[-1] + g)
        moments = [self.states[-1 - min(b, len(self.states) - 1)] for b in reversed(back)]
        self.gl.make_current()
        row = 0
        for side in sides:
            for qpos in moments:
                self.scratch.qpos[:] = qpos if side == "robot" else self.mirrored(qpos)
                mujoco.mj_forward(self.env.model, self.scratch)
                mujoco.mjv_updateScene(self.env.model, self.scratch, self.option, None, self.view,
                                       mujoco.mjtCatBit.mjCAT_ALL, self.scene)
                mujoco.mjr_render(mujoco.MjrRect(0, row * HEIGHT, WIDTH, HEIGHT), self.scene, self.context)
                row += 1
        pixels = np.empty((row * HEIGHT, WIDTH, 3), dtype=np.uint8)
        mujoco.mjr_readPixels(pixels, None, mujoco.MjrRect(0, 0, WIDTH, row * HEIGHT), self.context)
        # Rows come back bottom up
        images = np.stack([pixels[i * HEIGHT:(i + 1) * HEIGHT][::-1] for i in range(row)])
        return images.reshape(len(sides), FRAMES, HEIGHT, WIDTH, 3)

    def mallet(self, side):
        mj, env = self.mj, self.env
        flip = 1.0 if side == "robot" else -1.0
        position = env.position(side) * flip + self.rng.normal(0.0, 0.002, 2)
        velocity = env.velocity(side) * flip + self.rng.normal(0.0, 0.02, 2)
        return np.concatenate((position / (mj.HALF_WIDTH, mj.HALF_LENGTH), velocity / mj.MALLET_SPEED)).astype(np.float32)

    # The exact state from one side's point of view, for the critic
    def truth(self, side):
        mj, env = self.mj, self.env
        flip = 1.0 if side == "robot" else -1.0
        other = "opponent" if side == "robot" else "robot"
        size = np.array((mj.HALF_WIDTH, mj.HALF_LENGTH))
        parts = []
        for body, scale in (("puck", mj.PUCK_MAX_SPEED), (side, mj.MALLET_SPEED), (other, mj.MALLET_SPEED)):
            parts += [env.position(body) * flip / size, env.velocity(body) * flip / scale]
        return np.concatenate(parts).astype(np.float32)

    # Frozen CNN points and the mallet state: all the actor gets
    def see(self, sides):
        images = torch.from_numpy(self.frames(sides).copy()).permute(0, 1, 4, 2, 3).float() / 255
        with torch.no_grad():
            try:
                points = self.net.encoder(images.flatten(0, 1).to(self.device)).cpu()
            except RuntimeError as error:   # the graphics chip can run out of memory: carry on without it
                print(f"CNN moved to the CPU: {error}", flush=True)
                self.device = "cpu"
                self.net.encoder.to(self.device)
                points = self.net.encoder(images.flatten(0, 1))
        points = points.reshape(len(sides), -1)
        mallets = torch.from_numpy(np.stack([self.mallet(side) for side in sides]))
        return torch.cat((points, mallets), dim=1)

    # One decision (4 steps). actions are in each side's own frame. Returns rewards, goal and whether the round ended
    def step(self, actions):
        env, mj = self.env, self.mj
        world = {side: actions[side] * (1.0 if side == "robot" else -1.0) for side in actions}
        if "opponent" not in world:
            world["opponent"] = self.teacher.act(env, side="opponent")
        rewards = {"robot": 0.0, "opponent": 0.0}
        for side in actions:
            action = np.clip(actions[side], -1.0, 1.0)
            action = action / max(np.linalg.norm(action), 1.0)
            # Cost of moving, and of changing the command
            rewards[side] += self.decision_steps * MOVE * np.linalg.norm(action)
            rewards[side] += JITTER * np.sum((action - self.previous[side]) ** 2)
            self.previous[side] = action

        goal = 0
        for _ in range(self.decision_steps):
            before = {body: env.position(body) for body in ("puck", "robot", "opponent")}
            velocity_before = env.velocity("puck")
            self.closest = {"robot": 9.0, "opponent": 9.0}
            goal = env.step(world["robot"], world["opponent"])
            self.states.append(env.data.qpos.copy())
            self.steps += 1
            puck, velocity = env.position("puck"), env.velocity("puck")
            self.stalled = self.stalled + 1 if np.linalg.norm(velocity) < 0.03 else 0

            # A side wall turned it round
            if velocity_before[0] * velocity[0] < 0 and abs(puck[0]) > mj.HALF_WIDTH - mj.PUCK_RADIUS - 0.06:
                for side in self.banked:
                    self.banked[side] = True

            for side in rewards:
                flip = 1.0 if side == "robot" else -1.0
                if goal:
                    scored = goal == (1 if side == "robot" else -1)
                    rewards[side] += GOAL if scored else CONCEDED
                    if scored and self.last_touch == side and self.banked[side]:
                        rewards[side] += BANK_GOAL
                    continue
                hit = self.closest[side] < mj.PUCK_RADIUS + mj.MALLET_RADIUS + 0.008
                if hit and not self.hitting[side]:
                    rewards[side] += self.hit_reward(puck * flip, velocity * flip, before["puck"] * flip,
                                                     velocity_before * flip)
                    self.last_touch, self.banked[side] = side, False
                self.hitting[side] = hit
                rewards[side] += self.position_reward(before["puck"] * flip, before[side] * flip, puck * flip,
                                                      env.position(side) * flip)
            if goal:
                break
        over = bool(goal) or self.stalled > 2 * mj.CONTROL_HZ or self.steps >= 20 * mj.CONTROL_HZ
        return rewards, goal, over

    # Whether a puck moving like this goes into the goal at the end it is heading for, counting side wall bounces.
    # Also the number of bounces
    def on_target(self, puck, velocity):
        mj = self.mj
        wall = mj.HALF_WIDTH - mj.PUCK_RADIUS
        if abs(velocity[1]) <= 0.05:
            return False, 0
        end = mj.HALF_LENGTH if velocity[1] > 0 else -mj.HALF_LENGTH
        x = puck[0] + velocity[0] * (end - puck[1]) / velocity[1]
        bounces = int((abs(x) + wall) // (2 * wall))
        folded = (x + wall) % (4 * wall)
        folded = folded - wall if folded <= 2 * wall else 3 * wall - folded
        return abs(folded) < mj.HALF_GOAL, bounces

    # Everything here is from one side's view: its own goal is at +y, it attacks toward -y
    def hit_reward(self, puck, velocity, puck_before, velocity_before):
        mj = self.mj
        top = mj.PUCK_MAX_SPEED
        forward = -velocity[1]
        reward = HIT_DIRECTION * forward / top if forward > 0 else HIT_BACKWARD
        on_target, bounces = self.on_target(puck, velocity)
        if forward > 0 and on_target:
            reward += SHOT_ON_GOAL + (BANK_SHOT if bounces else 0.0)
        # It was going into our goal and now it is not
        if velocity_before[1] > 0 and self.on_target(puck_before, velocity_before)[0] and not (velocity[1] > 0 and on_target):
            reward += SAVE
        if puck_before[1] > 0:   # hit on our half
            fast, slow = np.linalg.norm(velocity_before) / top, np.linalg.norm(velocity) / top
            if velocity_before[1] > 0 and fast >= CONTROL_MIN_SPEED and slow <= CONTROL_MAX_SPEED_AFTER:
                reward += CONTROL * (fast - slow)
            if forward > 0:
                reward += FAST_RETURN * min(forward / top, 1.0) ** 2
        return reward

    def position_reward(self, puck_before, me_before, puck, me):
        mj = self.mj
        length = 2 * mj.HALF_LENGTH
        soft = mj.HALF_LENGTH - 0.10 * length   # meant to stay in front of this
        reward = 0.0
        if puck_before[1] > 0:
            reward += APPROACH * (np.linalg.norm(puck_before - me_before) - np.linalg.norm(puck - me))
            reward += COME_OUT * np.clip((soft - me[1]) / (0.15 * length), 0.0, 1.0)
        else:
            home = np.array((0.0, mj.HALF_LENGTH - HOME_BACK))
            reward += HOME * np.clip(1.0 - np.linalg.norm(me - home) / HOME_REACH, 0.0, 1.0)
        if puck[1] >= me[1]:
            reward += PUCK_BEHIND
        reward += DEEP * np.clip((me[1] - soft) / (0.05 * length), 0.0, 1.0)
        return reward


def worker(pipe, seed, model_state, teacher_path):
    torch.set_num_threads(1)
    torch.manual_seed(seed)
    game = Game(seed, model_state, teacher_path)
    actor = game.net.policy
    game.new_round()
    while True:
        message = pipe.recv()
        if message is None:
            return
        actor.load_state_dict(message["actor"])
        std = message["std"]
        if message.get("snapshot"):
            older = AirHockeyNet().policy
            older.load_state_dict(message["snapshot"])
            game.older = (game.older + [older.eval()])[-20:]
        if "goals" in message:
            pipe.send(evaluate(game, actor, message["goals"]))
            game.new_round()
        else:
            pipe.send(collect(game, actor, std, message["decisions"]))


def collect(game, actor, std, decisions):
    streams = {side: {k: [] for k in ("seen", "truth", "next", "action", "logp", "reward", "terminal", "done")}
               for side in ("robot", "opponent")}
    goals = [0, 0]
    for t in range(decisions):
        # Older copies and the teacher only play, their moves are not learned from
        learning = ["robot", "opponent"] if game.opponent == "self" else ["robot"]
        playing = ["robot"] if game.opponent == "teacher" else ["robot", "opponent"]
        seen = game.see(playing)
        actions, records = {}, {}
        with torch.no_grad():
            for i, side in enumerate(playing):
                policy = actor if side in learning else game.old_policy
                distribution = Normal(policy(seen[i]), std)
                raw = distribution.sample()
                actions[side] = raw.numpy()
                if side in learning:
                    records[side] = (seen[i].numpy(), game.truth(side), raw.numpy(), distribution.log_prob(raw).sum().item())
        rewards, goal, over = game.step(actions)
        if goal:
            goals[0 if goal == 1 else 1] += 1
        for side, (points, truth, raw, logp) in records.items():
            s = streams[side]
            values = (points, truth, game.truth(side), raw, logp, rewards[side], float(bool(goal)),
                      float(over or t == decisions - 1))
            for key, value in zip(s, values):
                s[key].append(value)
        if over:
            game.new_round()
        # A side that stops learning next round must not chain its advantages into a later one
        for side in records:
            if game.opponent != "self" and side == "opponent":
                streams[side]["done"][-1] = 1.0
    return {key: np.array(streams["robot"][key] + streams["opponent"][key], dtype=np.float32)
            for key in streams["robot"]}


# Against the PPO model only, no exploring
def evaluate(game, actor, goals):
    score = [0, 0]
    decisions = 0
    while sum(score) < goals and decisions < goals * 400:
        game.new_round()
        game.opponent = "teacher"
        over = False
        while not over and sum(score) < goals:
            seen = game.see(["robot"])
            with torch.no_grad():
                action = actor(seen[0]).numpy()
            _, goal, over = game.step({"robot": action})
            decisions += 1
            if goal:
                score[0 if goal == 1 else 1] += 1
    return score


# ---------------------------------------------------------------- the learner

def update(actor, log_std, critic, optimizers, data, train_actor):
    seen, truth, actions = (torch.from_numpy(data[k]) for k in ("seen", "truth", "action"))
    with torch.no_grad():
        values = critic(truth).squeeze(-1).numpy()
        next_values = critic(torch.from_numpy(data["next"])).squeeze(-1).numpy()
    deltas = data["reward"] + GAMMA * next_values * (1 - data["terminal"]) - values
    advantages = np.zeros_like(deltas)
    last = 0.0
    for t in range(len(deltas) - 1, -1, -1):
        last = deltas[t] + GAMMA * LAMBDA * (1 - data["done"][t]) * last
        advantages[t] = last
    returns = torch.from_numpy(advantages + values)
    advantages = torch.from_numpy((advantages - advantages.mean()) / (advantages.std() + 1e-8))
    old_logp = torch.from_numpy(data["logp"])

    for _ in range(EPOCHS):
        kl = []
        for idx in torch.randperm(len(returns)).split(MINIBATCH):
            critic_loss = (critic(truth[idx]).squeeze(-1) - returns[idx]).pow(2).mean()
            optimizers[1].zero_grad()
            critic_loss.backward()
            optimizers[1].step()
            if not train_actor:
                continue
            std = log_std.exp().clamp(min=MIN_STD)
            logp = Normal(actor(seen[idx]), std).log_prob(actions[idx]).sum(-1)
            ratio = (logp - old_logp[idx]).exp()
            loss = -torch.min(ratio * advantages[idx], ratio.clamp(1 - CLIP, 1 + CLIP) * advantages[idx]).mean()
            optimizers[0].zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(actor.parameters(), 0.5)
            optimizers[0].step()
            kl.append((old_logp[idx] - logp).mean().item())
        # Stops early if the policy has already moved a fair way from the one that collected the data
        if kl and np.mean(kl) > 0.02:
            break
    return 1 - np.var(returns.numpy() - values) / (np.var(returns.numpy()) + 1e-8)


def main():
    from teacher import DEFAULT_TEACHER

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--start", default=os.path.join(HERE, "checkpoints", "best.pt"))
    parser.add_argument("--out", default=os.path.join(HERE, "checkpoints", "rl"))
    parser.add_argument("--teacher", default=DEFAULT_TEACHER)
    parser.add_argument("--minutes", type=float, default=360)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--decisions", type=int, default=1536, help="per worker per update")
    parser.add_argument("--eval_every", type=int, default=75)
    parser.add_argument("--baseline", type=float, default=None,
                        help="the starting network's known share of goals, to skip testing it again")
    parser.add_argument("--eval_goals", type=int, default=240)
    args = parser.parse_args()
    os.makedirs(args.out, exist_ok=True)
    torch.set_num_threads(4)

    net = AirHockeyNet()
    saved = torch.load(args.start, map_location="cpu")
    net.load_state_dict(saved["model"])
    critic = make_critic()
    log_std = nn.Parameter(torch.full((2,), float(np.log(START_STD))))
    iteration, best = 0, 0.0
    if "critic" in saved:   # continuing an RL run
        critic.load_state_dict(saved["critic"])
        log_std.data = saved["log_std"]
        iteration, best = saved["iteration"], saved["best"]
    optimizers = (torch.optim.Adam(list(net.policy.parameters()) + [log_std], lr=ACTOR_LR),
                  torch.optim.Adam(critic.parameters(), lr=CRITIC_LR))

    pipes, processes = [], []
    for i in range(args.workers):
        here, there = mp.Pipe()
        process = mp.Process(target=worker, args=(there, int(time.time()) + i, net.state_dict(), args.teacher),
                             daemon=True)
        process.start()
        pipes.append(here)
        processes.append(process)

    def ask(extra):
        message = {"actor": net.policy.state_dict(), "std": log_std.detach().exp().clamp(min=MIN_STD), **extra}
        for pipe in pipes:
            pipe.send(message)
        return [pipe.recv() for pipe in pipes]

    def save(name):
        torch.save({"model": net.state_dict(), "critic": critic.state_dict(), "log_std": log_std.detach(),
                    "iteration": iteration, "best": best}, os.path.join(args.out, name))

    def test():
        nonlocal best
        scores = np.sum(ask({"goals": -(-args.eval_goals // args.workers)}), axis=0)
        share = float(scores[0] / max(scores.sum(), 1))
        print(f"{time.strftime('%H:%M')} TEST after {iteration} updates: network {scores[0]} - {scores[1]} PPO model "
              f"({share:.0%})", flush=True)
        if share > best:
            best = share
            save("best.pt")

    start = time.time()
    snapshot = None
    print(f"starting from {args.start}", flush=True)
    if args.baseline is None:
        test()
    else:
        best = max(best, args.baseline)
    while time.time() - start < args.minutes * 60:
        began = time.time()
        batches = ask({"decisions": args.decisions, "snapshot": snapshot})
        snapshot = None
        data = {key: np.concatenate([b[key] for b in batches]) for key in batches[0]}
        warm = iteration >= CRITIC_WARMUP
        explained = update(net.policy, log_std, critic, optimizers, data, warm)
        iteration += 1
        if iteration % 3 == 0:
            snapshot = {k: v.clone() for k, v in net.policy.state_dict().items()}
        print(f"{time.strftime('%H:%M')} update {iteration}: {len(data['reward'])} samples, reward per decision "
              f"{data['reward'].mean():+.3f}, goals {int(data['terminal'].sum())}, critic explains {explained:.0%}, "
              f"std {log_std.exp().mean().item():.2f}, {time.time() - began:.0f} s", flush=True)
        save("last.pt")
        if iteration % 10 == 0:
            save(f"update_{iteration}.pt")
        if iteration % args.eval_every == 0:
            test()
    test()
    for pipe in pipes:
        pipe.send(None)


if __name__ == "__main__":
    main()
