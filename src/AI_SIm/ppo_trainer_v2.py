from simulation import *
from policy import *
import simulation


# Copy of ppo_trainer.py (which is left alone) with these additions:
#   --opponent / --move_penalty, to pick what is trained against and how much moving costs
#   --shot_reward / --bank_reward, to pick how much a shot on goal pays
#   a deterministic evaluation every --eval_every updates (goals scored and conceded, not just reward)
#   --reward_scale, so the critic sees smaller numbers if needed
#   --self_play, to also train against saved copies of itself

import argparse
import copy
import math
import os
import time
import random
parser = argparse.ArgumentParser()
parser.add_argument("--out", default="ppo_policy_v2.pt", help="Where the trained policy is saved (checkpoints go in checkpoints/<name>/)")
parser.add_argument("--resume", nargs="?", const="ppo_policy_v2.pt", default=None, help="Continue training from a saved policy")
parser.add_argument("--opponent", choices=OPPONENT_STYLES, default="passive", help="Who the red mallet plays like during training")
parser.add_argument("--move_penalty", type=float, default=None, help="Overrides MOVE_PENALTY in simulation.py (0 turns it off)")
parser.add_argument("--shot_reward", type=float, default=None, help="Overrides SHOT_ON_GOAL_REWARD in simulation.py (full game only)")
parser.add_argument("--bank_reward", type=float, default=None, help="Overrides BANK_SHOT_REWARD in simulation.py (full game only)")
parser.add_argument("--bank_goal_reward", type=float, default=None, help="Overrides BANK_GOAL_REWARD in simulation.py (full game only)")
parser.add_argument("--control_reward", type=float, default=None, help="Overrides CONTROL_REWARD in simulation.py (full game only)")
parser.add_argument("--fast_return_reward", type=float, default=None, help="Overrides FAST_RETURN_REWARD in simulation.py (full game only)")
parser.add_argument("--goalie_rounds", type=float, default=0.0, help="Fraction of rounds against the goalie opponent, picked before self-play and --opponent")
parser.add_argument("--come_out_reward", type=float, default=None, help="Overrides COME_OUT_REWARD in simulation.py (full game only)")
parser.add_argument("--goal_speed_reward", type=float, default=None, help="Overrides GOAL_SPEED_REWARD in simulation.py (0 turns it off)")
parser.add_argument("--jitter_penalty", type=float, default=None, help="Overrides JITTER_PENALTY in simulation.py (0 turns it off)")
parser.add_argument("--drill_rounds", type=float, default=0.0, help="Fraction of rounds that are trap drills: a fast shot at the robot, rewarded only for stopping it")
parser.add_argument("--drill_level_up", type=float, default=0.6, help="Trap rate over the last --drill_window drills that raises the drill level by 0.1")
parser.add_argument("--drill_window", type=int, default=30, help="Drills counted for --drill_level_up (only a few happen per update, games are long)")
parser.add_argument("--trap_reward", type=float, default=None, help="Overrides TRAP_REWARD in simulation.py (trap drill)")
parser.add_argument("--trap_rounds", type=float, default=0.0, help="Fraction of rounds that start with a fast shot at the robot, practice for slowing the puck down")
parser.add_argument("--strike_rounds", type=float, default=0.0, help="Fraction of rounds that are strike drills (no opponent): control a hard shot then score, or score a slow one. The best policy is then picked by the drill")
parser.add_argument("--split", default=None, help="Shares of training time as normal,strike,behind[,attack] (e.g. 0.4,0.2,0.2,0.2), replaces --strike_rounds")
parser.add_argument("--minutes", type=float, default=0.0, help="Stop after this much training time (0 = only --updates counts)")
parser.add_argument("--reset_std", type=float, default=None, help="After --resume, set the action noise back to this (more exploration, the floor is 0.2)")
parser.add_argument("--reward_scale", type=float, default=1.0, help="Rewards are multiplied by this before the critic and advantages see them")
parser.add_argument("--eval_every", type=int, default=20, help="Updates between evaluations (0 = never)")
parser.add_argument("--eval_rounds", type=int, default=20, help="Rounds per evaluation opponent")
parser.add_argument("--eval_opponents", default="passive,wanderer,chaser,attacker", help="Comma separated opponents to evaluate against")
parser.add_argument("--seed", type=int, default=0)
parser.add_argument("--self_play", type=float, default=0.0, help="Fraction of rounds played against a saved copy of the policy instead of --opponent (0 = off)")
parser.add_argument("--snapshot_every", type=int, default=20, help="Updates between copies of the policy added to the self-play pool")
parser.add_argument("--pool_size", type=int, default=20, help="Most recent copies kept in the self-play pool")
parser.add_argument("--puck_drag", type=float, default=None, help="Puck slowdown in px/s^2 (simulation.py default is 32)")
parser.add_argument("--puck_max_speed", type=float, default=None, help="Puck speed limit in px/s (simulation.py default is 500, about 0.85 m/s). Also sets PUCK_SPEED_SCALE so the policy's inputs and the hit reward keep the same range")
parser.add_argument("--puck_delay", default=None, help="Delay on the puck the policy sees in ms, as min,max (default off)")
parser.add_argument("--action_smoothing", type=float, default=None, help="Time constant in ms of the filter on the policy's commands (default off)")

# Hyperparameters, each one works like --updates=1000 or --UPDATES=1000
for name, default in [("updates", 1000), ("rollout_steps", 2048), ("epochs", 10), ("minibatch_size", 256), ("gamma", 0.99), ("lambda", 0.95), ("lr", 3e-4), ("clip", 0.2), ("value_coef", 0.5), ("entropy_coef", 0.0), ("max_grad_norm", 0.5), ("action_repeat", ACTION_REPEAT), ("save_every", 100)]:
    parser.add_argument(f"--{name}", f"--{name.upper()}", type=type(default), default=default)

args = parser.parse_args()
print("settings:", vars(args))

if args.move_penalty is not None:
    simulation.MOVE_PENALTY = args.move_penalty

if args.shot_reward is not None:
    simulation.SHOT_ON_GOAL_REWARD = args.shot_reward

if args.bank_reward is not None:
    simulation.BANK_SHOT_REWARD = args.bank_reward

if args.bank_goal_reward is not None:
    simulation.BANK_GOAL_REWARD = args.bank_goal_reward

if args.control_reward is not None:
    simulation.CONTROL_REWARD = args.control_reward

if args.fast_return_reward is not None:
    simulation.FAST_RETURN_REWARD = args.fast_return_reward

if args.trap_reward is not None:
    simulation.TRAP_REWARD = args.trap_reward

if args.come_out_reward is not None:
    simulation.COME_OUT_REWARD = args.come_out_reward

if args.goal_speed_reward is not None:
    simulation.GOAL_SPEED_REWARD = args.goal_speed_reward

if args.jitter_penalty is not None:
    simulation.JITTER_PENALTY = args.jitter_penalty

if args.puck_delay is not None:
    simulation.PUCK_DELAY_MS = tuple(map(float, args.puck_delay.split(",")))

if args.action_smoothing is not None:
    simulation.ACTION_SMOOTHING_MS = args.action_smoothing

if args.puck_drag is not None:
    simulation.PUCK_DRAG = args.puck_drag

if args.puck_max_speed is not None:
    simulation.PUCK_MAX_SPEED = args.puck_max_speed
    simulation.PUCK_SPEED_SCALE = args.puck_max_speed

torch.manual_seed(args.seed)
enviorment = AirHockeyEnv(opponent=args.opponent, seed=args.seed)
enviorment.trap_rounds = args.trap_rounds
enviorment.drill_rounds = args.drill_rounds
enviorment.strike_rounds = args.strike_rounds

policy = ActorCritic()
if args.resume:
    policy.load_state_dict(torch.load(args.resume))
    print("resumed from", args.resume)

if args.reset_std is not None:
    with torch.no_grad():
        policy.actor.log_standard_deviation.fill_(math.log(args.reset_std))


GAMMA = args.gamma
LAMBDA = getattr(args, "lambda")
NUM_UPDATES = args.updates
ROLLOUT_STEPS = args.rollout_steps
EPOCHS = args.epochs
MINIBATCH_SIZE = args.minibatch_size


# Plays full rounds with the policy's mean action (no exploration noise) against fixed seeds
def evaluate(opponent, rounds):
    goals = conceded = 0
    total_return = 0.0
    for i in range(rounds):
        env = AirHockeyEnv(seed=10_000 + i, mode="full", opponent=opponent)
        observation = env.reset()
        done = False
        while not done:
            with torch.no_grad():
                _, action, _, _ = policy.act(torch.tensor(observation, dtype=torch.float32), explore=False)
            for _ in range(args.action_repeat):
                observation, step_reward, terminated, truncated, _ = env.step(action)
                total_return += step_reward
                if terminated or truncated:
                    break
            done = terminated or truncated
        goals += env.robot_score
        conceded += env.user_score
    return goals, conceded, total_return / rounds


# Strike drill with the mean action on fixed seeds: how many hard shots are controlled and then scored, and slow ones scored
def evaluate_strike(rounds):
    tally = dict(hard=0, controlled=0, hard_goals=0, slow=0, slow_goals=0, conceded=0)
    for i in range(rounds):
        env = AirHockeyEnv(seed=20_000 + i, opponent="idle")
        env.strike_rounds = 1.0
        observation = env.reset(seed=20_000 + i)
        done = False
        while not done:
            with torch.no_grad():
                _, action, _, _ = policy.act(torch.tensor(observation, dtype=torch.float32), explore=False)
            for _ in range(args.action_repeat):
                observation, _, terminated, truncated, info = env.step(action)
                done = terminated or truncated
                if done:
                    break
        tally["hard" if env.strike_hard else "slow"] += 1
        tally["controlled"] += env.strike_controlled
        tally["hard_goals" if env.strike_hard else "slow_goals"] += info["outcome"] == "scored"
        tally["conceded"] += info["outcome"] == "conceded"
    return tally


# Behind drill with the mean action on fixed seeds
def evaluate_behind(rounds):
    tally = dict(touched=0, scored=0, conceded=0)
    for i in range(rounds):
        env = AirHockeyEnv(seed=30_000 + i, opponent="idle")
        env.behind_rounds = 1.0
        observation = env.reset(seed=30_000 + i)
        done = False
        while not done:
            with torch.no_grad():
                _, action, _, _ = policy.act(torch.tensor(observation, dtype=torch.float32), explore=False)
            for _ in range(args.action_repeat):
                observation, _, terminated, truncated, info = env.step(action)
                done = terminated or truncated
                if done:
                    break
        tally["touched"] += env.robot_touched
        tally["scored"] += info["outcome"] == "scored"
        tally["conceded"] += info["outcome"] == "conceded"
    return tally


# Attack drill with the mean action on fixed seeds, half against the goalie and half against a copy of itself
def evaluate_attack(rounds):
    tally = dict(touched=0, scored=0, conceded=0)

    def current_policy(red_observation):
        with torch.no_grad():
            _, action, _, _ = policy.act(torch.tensor(red_observation, dtype=torch.float32), explore=False)
        return action.tolist()

    for i in range(rounds):
        env = AirHockeyEnv(seed=40_000 + i, opponent="goalie" if i % 2 else "self")
        env.opponent_policy = current_policy
        env.attack_rounds = 1.0
        observation = env.reset(seed=40_000 + i)
        done = False
        while not done:
            action = current_policy(observation)
            for _ in range(args.action_repeat):
                observation, _, terminated, truncated, info = env.step(action)
                done = terminated or truncated
                if done:
                    break
        tally["touched"] += env.robot_touched
        tally["scored"] += info["outcome"] == "scored"
        tally["conceded"] += info["outcome"] == "conceded"
    return tally


optimizer = torch.optim.Adam(policy.parameters(), lr=args.lr)

# Self-play: past copies of the policy, one is picked at random to be the red mallet for a round
# (old copies too, not just the latest, so it does not forget how to beat simpler play)
opponent_pool = []
opponent_network = ActorCritic()
opponent_rng = random.Random(args.seed)


def opponent_policy(red_observation):
    with torch.no_grad():
        _, action, _, _ = opponent_network.act(torch.tensor(red_observation, dtype=torch.float32))
    return action.tolist()


# --split: target share of sim steps per kind of round (rounds differ a lot in length, so counting rounds would not work)
split = dict(zip(("normal", "strike", "behind", "attack"), map(float, args.split.split(",")))) if args.split else None
kind_steps = dict.fromkeys(("normal", "strike", "behind", "attack"), 0)
kind = "normal"


# Picks who red is for the next round, call it before every reset
def pick_opponent():
    global kind
    if split:
        kind = min((k for k in split if split[k] > 0), key=lambda k: kind_steps[k] / split[k])
        enviorment.strike_rounds = 1.0 if kind == "strike" else 0.0
        enviorment.behind_rounds = 1.0 if kind == "behind" else 0.0
        enviorment.attack_rounds = 1.0 if kind == "attack" else 0.0
    # The attack drill needs a defender: half the goalie, half a saved copy
    if kind == "attack" and (not opponent_pool or opponent_rng.random() < 0.5):
        enviorment.opponent = "goalie"
    elif kind == "attack":
        opponent_network.load_state_dict(opponent_rng.choice(opponent_pool))
        enviorment.opponent = "self"
        enviorment.opponent_policy = opponent_policy
    elif args.goalie_rounds and opponent_rng.random() < args.goalie_rounds:
        enviorment.opponent = "goalie"
    elif opponent_pool and opponent_rng.random() < args.self_play:
        opponent_network.load_state_dict(opponent_rng.choice(opponent_pool))
        enviorment.opponent = "self"
        enviorment.opponent_policy = opponent_policy
    else:
        enviorment.opponent = args.opponent


if args.self_play:
    opponent_pool.append(copy.deepcopy(policy.state_dict()))
pick_opponent()
observation = enviorment.reset()
out_stem = os.path.splitext(os.path.basename(args.out))[0]
best_score = None

training_seconds = 0.0
last_time = time.monotonic()

for update in range(NUM_UPDATES):
    # Counted update by update and capped, so a laptop that slept does not use up the time
    now = time.monotonic()
    training_seconds += min(now - last_time, 300.0)
    last_time = now
    if args.minutes and training_seconds >= args.minutes * 60:
        break
    total_reward = 0
    reward_parts_total = {}
    drills = traps = 0
    if update == 0:
        recent_drills = []
    critic_values = []
    advantages = []
    rewards = []
    states = []
    actions = []
    log_probs = []
    dones = []
    terminateds = []
    next_states = []

    for i in range(ROLLOUT_STEPS):

        policy_observation = torch.Tensor(observation)
        states.append(observation)

        with torch.no_grad():
            raw_action, action, log_probability, critic_value = policy.act(policy_observation)

        actions.append(raw_action)
        log_probs.append(log_probability)

        # The same action is held for action_repeat sim steps and the rewards add up
        reward = 0
        for _ in range(args.action_repeat):
            next_observation, step_reward, terminated, truncated, info = enviorment.step(action)
            kind_steps[kind] += 1
            reward += step_reward
            for name, value in info["reward_parts"].items():
                reward_parts_total[name] = reward_parts_total.get(name, 0) + value
            if terminated or truncated:
                break

        done = terminated or truncated
        dones.append(done)
        terminateds.append(terminated)
        next_states.append(next_observation)

        critic_values.append(critic_value)
        rewards.append(reward)

        total_reward += reward

        if terminated or truncated:
            if info.get("drill"):
                drills += 1
                traps += info["outcome"] == "trapped"
                recent_drills.append(info["outcome"] == "trapped")
            pick_opponent()
            observation = enviorment.reset()
        else:
            observation = next_observation

    # The log probabilities recomputed now must match the stored ones (ratio 1)
    with torch.no_grad():
        new_log_probs, _, _ = policy.evaluate(
            torch.tensor(states, dtype=torch.float32), torch.stack(actions)
        )

    ratio = torch.exp(new_log_probs - torch.stack(log_probs))
    assert torch.allclose(ratio, torch.ones_like(ratio), atol=1e-3), "ratio is not 1: log-probs do not match"

    with torch.no_grad():
        next_values = policy.critic(torch.tensor(next_states, dtype=torch.float32))

    values = torch.stack(critic_values)
    reward_tensor = torch.tensor(rewards, dtype=torch.float32) * args.reward_scale
    terminated_tensor = torch.tensor(terminateds, dtype=torch.float32)
    done_tensor = torch.tensor(dones, dtype=torch.float32)

    deltas = reward_tensor + GAMMA * next_values * (1 - terminated_tensor) - values

    advantages = torch.zeros(ROLLOUT_STEPS)
    last_advantage = 0
    for t in reversed(range(ROLLOUT_STEPS)):
        last_advantage = deltas[t] + GAMMA * LAMBDA * (1 - done_tensor[t]) * last_advantage
        advantages[t] = last_advantage

    returns = advantages + values

    old_log_probs = torch.stack(log_probs)
    states_tensor = torch.tensor(states, dtype=torch.float32)
    actions_tensor = torch.stack(actions)
    normalized_advantages = (advantages - advantages.mean()) / (advantages.std() + 1e-8)

    for epoch in range(EPOCHS):
        shuffled = torch.randperm(ROLLOUT_STEPS)
        for start in range(0, ROLLOUT_STEPS, MINIBATCH_SIZE):
            idx = shuffled[start:start + MINIBATCH_SIZE]

            # Critic loss
            new_log_probs, entropy, new_values = policy.evaluate(states_tensor[idx], actions_tensor[idx])
            critic_loss = ((new_values - returns[idx]) ** 2).mean()

            # Actor loss
            ratio = torch.exp(new_log_probs - old_log_probs[idx])
            unclipped = ratio * normalized_advantages[idx]
            clipped = torch.clamp(ratio, 1 - args.clip, 1 + args.clip) * normalized_advantages[idx]
            actor_loss = -torch.min(unclipped, clipped).mean()

            entropy_loss = entropy.mean()
            total_loss = actor_loss + args.value_coef * critic_loss - args.entropy_coef * entropy_loss

            optimizer.zero_grad()
            total_loss.backward()
            torch.nn.utils.clip_grad_norm_(policy.parameters(), args.max_grad_norm)
            optimizer.step()

    # Trap drill: harder once it traps most of them
    drill_text = ""
    if args.drill_rounds:
        recent_drills = recent_drills[-args.drill_window:]
        drill_text = f" drill level={enviorment.drill_level:.1f} traps={traps}/{drills} recent={sum(recent_drills)}/{len(recent_drills)}"
        if len(recent_drills) >= args.drill_window and sum(recent_drills) / len(recent_drills) >= args.drill_level_up:
            enviorment.drill_level = min(1.0, enviorment.drill_level + 0.1)
            recent_drills = []

    std = policy.actor.log_standard_deviation.exp().clamp(min=MIN_STANDARD_DEVIATION).tolist()
    print(update, round(total_reward, 1), round(actor_loss.item(), 4), round(critic_loss.item(), 3), f"std={std[0]:.3f},{std[1]:.3f}", {k: round(v, 1) for k, v in reward_parts_total.items()}, drill_text, flush=True)

    if args.eval_every and (update + 1) % args.eval_every == 0:
        line = []
        score = 0
        for opponent in args.eval_opponents.split(","):
            goals, conceded, mean_return = evaluate(opponent, args.eval_rounds)
            line.append(f"{opponent}: {goals} scored / {conceded} conceded of {args.eval_rounds} (return {mean_return:+.1f})")
            score += goals - conceded
        print(f"EVAL update {update + 1}: " + "; ".join(line), flush=True)
        if args.strike_rounds:
            tally = evaluate_strike(100)
            print(f"STRIKE update {update + 1}: {tally}", flush=True)
            drill_score = tally["controlled"] + tally["hard_goals"] + tally["slow_goals"] - tally["conceded"]
            # Drill only: judged by the drill. Mixed with normal rounds: both count, so neither gets forgotten
            score = drill_score if args.strike_rounds >= 1 else score + drill_score
        if split:
            tally = evaluate_strike(100)
            behind = evaluate_behind(100)
            total = sum(kind_steps.values())
            print(f"STRIKE update {update + 1}: {tally}", flush=True)
            print(f"BEHIND update {update + 1}: {behind}", flush=True)
            print(f"SPLIT update {update + 1}: " + ", ".join(f"{k} {v / total:.0%}" for k, v in kind_steps.items()), flush=True)
            # All three count toward the best model
            score += (tally["controlled"] + tally["hard_goals"] + tally["slow_goals"] - tally["conceded"]
                      + behind["scored"] - behind["conceded"])
            if split.get("attack"):
                attack = evaluate_attack(100)
                print(f"ATTACK update {update + 1}: {attack}", flush=True)
                score += attack["scored"] - attack["conceded"]
        # Keeps the best policy by goals scored minus conceded, added up over all evaluation opponents
        if best_score is None or score > best_score:
            best_score = score
            torch.save(policy.state_dict(), f"{out_stem}_best.pt")

    if args.self_play and (update + 1) % args.snapshot_every == 0:
        opponent_pool.append(copy.deepcopy(policy.state_dict()))
        if len(opponent_pool) > args.pool_size:
            opponent_pool.pop(0)

    if (update + 1) % args.save_every == 0:
        checkpoint_folder = os.path.join("checkpoints", out_stem)
        os.makedirs(checkpoint_folder, exist_ok=True)
        torch.save(policy.state_dict(), os.path.join(checkpoint_folder, f"{update + 1}.pt"))

torch.save(policy.state_dict(), args.out)
