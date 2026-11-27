from simulation import *
from policy import *
import simulation


# Copy of ppo_trainer.py (which is left alone) with three additions:
#   --opponent / --move_penalty, to pick what is trained against and how much moving costs
#   a deterministic evaluation every --eval_every updates (goals scored and conceded, not just reward)
#   --reward_scale, so the critic sees smaller numbers if needed

import argparse
import os
parser = argparse.ArgumentParser()
parser.add_argument("--out", default="ppo_policy_v2.pt", help="Where the trained policy is saved (checkpoints go in checkpoints/<name>/)")
parser.add_argument("--resume", nargs="?", const="ppo_policy_v2.pt", default=None, help="Continue training from a saved policy")
parser.add_argument("--opponent", choices=OPPONENT_STYLES, default="passive", help="Who the red mallet plays like during training")
parser.add_argument("--move_penalty", type=float, default=None, help="Overrides MOVE_PENALTY in simulation.py (0 turns it off)")
parser.add_argument("--reward_scale", type=float, default=1.0, help="Rewards are multiplied by this before the critic and advantages see them")
parser.add_argument("--eval_every", type=int, default=20, help="Updates between evaluations (0 = never)")
parser.add_argument("--eval_rounds", type=int, default=20, help="Rounds per evaluation opponent")
parser.add_argument("--eval_opponents", default="passive,wanderer,chaser,attacker", help="Comma separated opponents to evaluate against")
parser.add_argument("--seed", type=int, default=0)
parser.add_argument("--puck_drag", type=float, default=None, help="Puck slowdown in px/s^2 (simulation.py default is 32)")
parser.add_argument("--puck_max_speed", type=float, default=None, help="Puck speed limit in px/s (simulation.py default is 500, about 0.85 m/s). Also sets PUCK_SPEED_SCALE so the policy's inputs and the hit reward keep the same range")

# Hyperparameters, each one works like --updates=1000 or --UPDATES=1000
for name, default in [("updates", 1000), ("rollout_steps", 2048), ("epochs", 10), ("minibatch_size", 256), ("gamma", 0.99), ("lambda", 0.95), ("lr", 3e-4), ("clip", 0.2), ("value_coef", 0.5), ("entropy_coef", 0.0), ("max_grad_norm", 0.5), ("action_repeat", ACTION_REPEAT), ("save_every", 100)]:
    parser.add_argument(f"--{name}", f"--{name.upper()}", type=type(default), default=default)

args = parser.parse_args()
print("settings:", vars(args))

if args.move_penalty is not None:
    simulation.MOVE_PENALTY = args.move_penalty

if args.puck_drag is not None:
    simulation.PUCK_DRAG = args.puck_drag

if args.puck_max_speed is not None:
    simulation.PUCK_MAX_SPEED = args.puck_max_speed
    simulation.PUCK_SPEED_SCALE = args.puck_max_speed

torch.manual_seed(args.seed)
enviorment = AirHockeyEnv(opponent=args.opponent, seed=args.seed)

policy = ActorCritic()
if args.resume:
    policy.load_state_dict(torch.load(args.resume))
    print("resumed from", args.resume)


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


optimizer = torch.optim.Adam(policy.parameters(), lr=args.lr)
observation = enviorment.reset()
out_stem = os.path.splitext(os.path.basename(args.out))[0]
best_score = None

for update in range(NUM_UPDATES):
    total_reward = 0
    reward_parts_total = {}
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

    std = policy.actor.log_standard_deviation.exp().clamp(min=MIN_STANDARD_DEVIATION).tolist()
    print(update, round(total_reward, 1), round(actor_loss.item(), 4), round(critic_loss.item(), 3), f"std={std[0]:.3f},{std[1]:.3f}", {k: round(v, 1) for k, v in reward_parts_total.items()}, flush=True)

    if args.eval_every and (update + 1) % args.eval_every == 0:
        line = []
        score = 0
        for opponent in args.eval_opponents.split(","):
            goals, conceded, mean_return = evaluate(opponent, args.eval_rounds)
            line.append(f"{opponent}: {goals} scored / {conceded} conceded of {args.eval_rounds} (return {mean_return:+.1f})")
            score += goals - conceded
        print(f"EVAL update {update + 1}: " + "; ".join(line), flush=True)
        # Keeps the best policy by goals scored minus conceded, added up over all evaluation opponents
        if best_score is None or score > best_score:
            best_score = score
            torch.save(policy.state_dict(), f"{out_stem}_best.pt")

    if (update + 1) % args.save_every == 0:
        checkpoint_folder = os.path.join("checkpoints", out_stem)
        os.makedirs(checkpoint_folder, exist_ok=True)
        torch.save(policy.state_dict(), os.path.join(checkpoint_folder, f"{update + 1}.pt"))

torch.save(policy.state_dict(), args.out)
