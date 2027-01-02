"""Trains a few training setups with the same settings and seeds, then compares them by goals.

    python compare_runs.py                             # old vs new shot reward, 3 seeds each
    python compare_runs.py --variants new,selfplay     # new shot reward with and without self-play
    python compare_runs.py --score_only                # only scores the runs that are already trained

Everything goes in checkpoints/compare_runs/ (not committed): one .log and the policies per run.
A run that already finished is skipped, so after an interruption just run the same command again
(a run that was cut off starts over). Use a different --folder if you change the settings.
"""

import argparse
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))

# name: extra trainer flags (the shared ones are in train() below)
VARIANTS = {
    "old": ["--shot_reward", "1.5", "--bank_reward", "0.5"],
    "new": ["--shot_reward", "0.3", "--bank_reward", "0.1"],
    "selfplay": ["--shot_reward", "0.3", "--bank_reward", "0.1", "--self_play", "0.7"],
    # Fine-tuning the best self-play model, with the bank goal / control / fast return rewards, and without them (to tell
    # whether the new rewards helped or it was just more training)
    "finetune": ["--shot_reward", "0.3", "--bank_reward", "0.1", "--self_play", "0.7", "--lr", "1e-4",
                 "--resume", os.path.join(HERE, "checkpoints", "compare_runs", "selfplay_seed2_best.pt")],
    "finetune_control": ["--shot_reward", "0.3", "--bank_reward", "0.1", "--self_play", "0.7", "--lr", "1e-4",
                         "--bank_goal_reward", "0", "--control_reward", "0", "--fast_return_reward", "0",
                         "--resume", os.path.join(HERE, "checkpoints", "compare_runs", "selfplay_seed2_best.pt")],
    # Round 2 from the best fine-tune: fast shots at the robot 30% of the time to practise slowing them down, more action
    # noise so it tries new moves, and bigger bank goal / control rewards
    "practice": ["--shot_reward", "0.3", "--bank_reward", "0.1", "--self_play", "0.7", "--lr", "2e-4",
                 "--trap_rounds", "0.3", "--reset_std", "0.4", "--bank_goal_reward", "5", "--control_reward", "1.5",
                 "--resume", os.path.join(HERE, "checkpoints", "finetune", "finetune_seed1_best.pt")],
    # Round 3 from the best practice run: a goalie that blocks straight shots in 25% of rounds (so trapping and banking
    # pay off), the come-out reward, and the 5% back limit (always on in simulation.py now)
    "goalie": ["--shot_reward", "0.3", "--bank_reward", "0.1", "--self_play", "0.7", "--lr", "2e-4",
               "--trap_rounds", "0.3", "--reset_std", "0.4", "--bank_goal_reward", "5", "--control_reward", "1.5",
               "--goalie_rounds", "0.25", "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
               "--resume", os.path.join(HERE, "checkpoints", "practice", "practice_seed1_best.pt")],
    # Round 4 from the best goalie run: trap drills in 30% of rounds (only stopping the puck is rewarded there)
    "drill": ["--shot_reward", "0.3", "--bank_reward", "0.1", "--self_play", "0.7", "--lr", "2e-4",
              "--drill_rounds", "0.3", "--reset_std", "0.4", "--bank_goal_reward", "5", "--control_reward", "1.5",
              "--goalie_rounds", "0.2", "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
              "--resume", os.path.join(HERE, "checkpoints", "goalie", "goalie_seed2_best.pt")],
    # Round 5: the drill starts slow and speeds up as it traps (the level), gives partial credit for slowing a shot,
    # and is 60% of rounds (drill rounds are short, so that is still a small share of the play time)
    "drill2": ["--shot_reward", "0.3", "--bank_reward", "0.1", "--self_play", "0.7", "--lr", "2e-4",
               "--drill_rounds", "0.6", "--reset_std", "0.4", "--bank_goal_reward", "5", "--control_reward", "1.5",
               "--goalie_rounds", "0.2", "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
               "--resume", os.path.join(HERE, "checkpoints", "goalie", "goalie_seed2_best.pt")],
    # Round 6: same rewards and mix as drill2, continued from the drill2 run that traps best (keeps its action noise)
    "drill3": ["--shot_reward", "0.3", "--bank_reward", "0.1", "--self_play", "0.7", "--lr", "2e-4",
               "--drill_rounds", "0.6", "--bank_goal_reward", "5", "--control_reward", "1.5",
               "--goalie_rounds", "0.2", "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
               "--resume", os.path.join(HERE, "checkpoints", "drill2", "drill2_seed1.pt")],
    # Round 7: puck limit 3 m/s (run with --puck_max_speed 1772) and a 10% back margin. No drills (they hurt normal
    # play), fast shots in 30% of rounds instead, more noise so it re-explores the faster game
    "fast": ["--shot_reward", "0.3", "--bank_reward", "0.1", "--self_play", "0.7", "--lr", "2e-4",
             "--trap_rounds", "0.3", "--reset_std", "0.4", "--bank_goal_reward", "5", "--control_reward", "1.5",
             "--goalie_rounds", "0.2", "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
             "--resume", os.path.join(HERE, "checkpoints", "goalie", "goalie_seed2_best.pt")],
    # Round 8: same as fast, continued from its best run (keeps its action noise). Run with --puck_max_speed 1772
    "fast2": ["--shot_reward", "0.3", "--bank_reward", "0.1", "--self_play", "0.7", "--lr", "2e-4",
              "--trap_rounds", "0.3", "--bank_goal_reward", "5", "--control_reward", "1.5",
              "--goalie_rounds", "0.2", "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
              "--resume", os.path.join(HERE, "checkpoints", "fast", "fast_seed1_best.pt")],
    # Round 9: same as fast2 plus the jitter penalty (JITTER_PENALTY, -0.01), continued from its best run.
    # Run with --puck_max_speed 1772
    "fast3": ["--shot_reward", "0.3", "--bank_reward", "0.1", "--self_play", "0.7", "--lr", "2e-4",
              "--trap_rounds", "0.3", "--bank_goal_reward", "5", "--control_reward", "1.5", "--jitter_penalty", "-0.01",
              "--goalie_rounds", "0.2", "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
              "--resume", os.path.join(HERE, "checkpoints", "fast2", "fast2_seed2_best.pt")],
    # Round 10: same as fast3 plus the goal speed bonus (GOAL_SPEED_REWARD, 5), continued from its best run.
    # Run with --puck_max_speed 1772
    "fast4": ["--shot_reward", "0.3", "--bank_reward", "0.1", "--self_play", "0.7", "--lr", "2e-4",
              "--trap_rounds", "0.3", "--bank_goal_reward", "5", "--control_reward", "1.5", "--jitter_penalty", "-0.01",
              "--goal_speed_reward", "5", "--goalie_rounds", "0.2", "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
              "--resume", os.path.join(HERE, "checkpoints", "fast3", "fast3_seed2_best.pt")],
    # Round 11: robot acceleration doubled to 20 m/s^2 (MALLET_ACCELERATION), continued from the fast3 best.
    # Goal speed bonus off again (fast4 showed no gain). Run with --puck_max_speed 1772
    # Mallet top speed is now 4 m/s (MALLET_SPEED) too, so noise is reset to re-explore. The first try at 2 m/s was stopped
    "fast5": ["--shot_reward", "0.3", "--bank_reward", "0.1", "--self_play", "0.7", "--lr", "2e-4",
              "--trap_rounds", "0.3", "--bank_goal_reward", "5", "--control_reward", "1.5", "--jitter_penalty", "-0.01",
              "--goal_speed_reward", "0", "--goalie_rounds", "0.2", "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
              "--reset_std", "0.4",
              "--resume", os.path.join(HERE, "checkpoints", "fast3", "fast3_seed2_best.pt")],
    # Round 12: stronger jitter penalty (-0.02) and shot on goal reward (0.5), continued from the 4 m/s
    # seed 1 best. Run with --puck_max_speed 1772
    "fast6": ["--shot_reward", "0.5", "--bank_reward", "0.1", "--self_play", "0.7", "--lr", "2e-4",
              "--trap_rounds", "0.3", "--bank_goal_reward", "5", "--control_reward", "1.5", "--jitter_penalty", "-0.02",
              "--goal_speed_reward", "0", "--goalie_rounds", "0.2", "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
              "--resume", os.path.join(HERE, "checkpoints", "fast5_4ms", "fast5_seed1_best.pt")],
    # Round 13: strike drill only (hard shots to control then score, slow ones to score), continued from the fast6
    # seed 1 best. Run with --puck_max_speed 1772
    "strike": ["--strike_rounds", "1", "--lr", "2e-4", "--reset_std", "0.35", "--jitter_penalty", "-0.02", "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
               "--resume", os.path.join(HERE, "checkpoints", "fast6", "fast6_seed1_best.pt")],
    # Round 14: strike drill mixed with normal rounds, continued from the fast6 seed 1 best. Drill rounds are about 1 s
    # and games about 17 s, so 90% of rounds as drills is about 40% of the training time. Run with --puck_max_speed 1772
    "mix": ["--strike_rounds", "0.9", "--shot_reward", "0.5", "--bank_reward", "0.1", "--self_play", "0.7", "--lr", "2e-4",
            "--trap_rounds", "0.3", "--bank_goal_reward", "5", "--control_reward", "1.5", "--jitter_penalty", "-0.02",
            "--goal_speed_reward", "0", "--goalie_rounds", "0.2", "--reset_std", "0.35",
            "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
            "--resume", os.path.join(HERE, "checkpoints", "fast6", "fast6_seed1_best.pt")],
    # Round 15: 40% self-play games, 30% hard shot drill, 30% behind drill (by training time), mallet limit back to 5%
    # with a penalty inside 10%. Continued from the mix seed 2 best. Run with --puck_max_speed 1772
    "behind": ["--split", "0.4,0.3,0.3", "--minutes", "180", "--shot_reward", "0.5", "--bank_reward", "0.1", "--self_play", "1",
               "--lr", "2e-4", "--trap_rounds", "0.3", "--bank_goal_reward", "5", "--control_reward", "1.5",
               "--jitter_penalty", "-0.02", "--goal_speed_reward", "0", "--reset_std", "0.35",
               "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
               "--resume", os.path.join(HERE, "checkpoints", "mix", "mix_seed2_best.pt")],
    # Round 16: same as "behind" plus a reward for waiting in the middle (x) while the puck is on the other half,
    # 1 hour from the behind seed 1 best. Run with --puck_max_speed 1772
    "center": ["--split", "0.4,0.3,0.3", "--minutes", "60", "--shot_reward", "0.5", "--bank_reward", "0.1", "--self_play", "1",
               "--lr", "2e-4", "--trap_rounds", "0.3", "--bank_goal_reward", "5", "--control_reward", "1.5",
               "--jitter_penalty", "-0.02", "--goal_speed_reward", "0", "--reset_std", "0.3",
               "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
               "--resume", os.path.join(HERE, "checkpoints", "behind", "behind_seed1_best.pt")],
    # Round 17: same rewards as "center" plus the attack drill (20% of training time, taken from strike and behind),
    # 1 hour from the center seed 0 best. Run with --puck_max_speed 1772
    "attack": ["--split", "0.4,0.2,0.2,0.2", "--minutes", "60", "--shot_reward", "0.5", "--bank_reward", "0.1", "--self_play", "1",
               "--lr", "2e-4", "--trap_rounds", "0.3", "--bank_goal_reward", "5", "--control_reward", "1.5",
               "--jitter_penalty", "-0.02", "--goal_speed_reward", "0", "--reset_std", "0.3",
               "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
               "--resume", os.path.join(HERE, "checkpoints", "center", "center_seed0_best.pt")],
    # Round 18: the "attack" settings for 8 more hours from the attack seed 1 best
    "attack8": ["--split", "0.4,0.2,0.2,0.2", "--minutes", "480", "--shot_reward", "0.5", "--bank_reward", "0.1", "--self_play", "1",
               "--lr", "2e-4", "--trap_rounds", "0.3", "--bank_goal_reward", "5", "--control_reward", "1.5",
               "--jitter_penalty", "-0.02", "--goal_speed_reward", "0", "--reset_std", "0.3",
               "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
               "--resume", os.path.join(HERE, "checkpoints", "attack", "attack_seed1_best.pt")],
    # Round 19: 6 more hours of the same, from the saved attack8 seed 2 best
    "attack6": ["--split", "0.4,0.2,0.2,0.2", "--minutes", "360", "--shot_reward", "0.5", "--bank_reward", "0.1", "--self_play", "1",
               "--lr", "2e-4", "--trap_rounds", "0.3", "--bank_goal_reward", "5", "--control_reward", "1.5",
               "--jitter_penalty", "-0.02", "--goal_speed_reward", "0", "--reset_std", "0.3",
               "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
               "--resume", os.path.join(HERE, "checkpoints", "saved", "best_2026-12-25_attack8_seed2.pt")],
    # Round 20: same as "attack6" but 40% of normal games are against the scripted opponents (--opponent mixed)
    # instead of all self-play, 2 hours from the saved attack6 seed 0 best
    "scripted": ["--split", "0.4,0.2,0.2,0.2", "--minutes", "120", "--shot_reward", "0.5", "--bank_reward", "0.1", "--self_play", "0.6",
               "--lr", "2e-4", "--trap_rounds", "0.3", "--bank_goal_reward", "5", "--control_reward", "1.5",
               "--jitter_penalty", "-0.02", "--goal_speed_reward", "0", "--reset_std", "0.3",
               "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
               "--resume", os.path.join(HERE, "checkpoints", "saved", "best_2026-12-25_attack6_seed0.pt")],
    # Round 21: same as "scripted" plus a 15 to 35 ms delay on the puck, 1 hour from the saved scripted seed 1 best
    "delay": ["--split", "0.4,0.2,0.2,0.2", "--minutes", "60", "--shot_reward", "0.5", "--bank_reward", "0.1", "--self_play", "0.6",
               "--lr", "2e-4", "--trap_rounds", "0.3", "--bank_goal_reward", "5", "--control_reward", "1.5",
               "--jitter_penalty", "-0.02", "--goal_speed_reward", "0", "--reset_std", "0.3", "--puck_delay", "15,35",
               "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
               "--resume", os.path.join(HERE, "checkpoints", "saved", "best_2026-12-25_scripted_seed1.pt")],
    # Round 22: 9 more hours of "delay" from its seed 0 best, keeping its action noise (no --reset_std)
    "delay9": ["--split", "0.4,0.2,0.2,0.2", "--minutes", "540", "--shot_reward", "0.5", "--bank_reward", "0.1", "--self_play", "0.6",
               "--lr", "2e-4", "--trap_rounds", "0.3", "--bank_goal_reward", "5", "--control_reward", "1.5",
               "--jitter_penalty", "-0.02", "--goal_speed_reward", "0", "--puck_delay", "15,35",
               "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
               "--resume", os.path.join(HERE, "checkpoints", "saved", "best_2026-12-25_delay_seed0.pt")],
    # Round 23: the "scripted" settings plus the puck delay and a 50 ms command filter (against jitter),
    # 2 hours from the saved scripted seed 1 best
    "smooth": ["--split", "0.4,0.2,0.2,0.2", "--minutes", "120", "--shot_reward", "0.5", "--bank_reward", "0.1", "--self_play", "0.6",
               "--lr", "2e-4", "--trap_rounds", "0.3", "--bank_goal_reward", "5", "--control_reward", "1.5",
               "--jitter_penalty", "-0.02", "--goal_speed_reward", "0", "--puck_delay", "15,35", "--action_smoothing", "50",
               "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
               "--resume", os.path.join(HERE, "checkpoints", "saved", "best_2026-12-25_scripted_seed1.pt")],
    # Round 24: the "attack" settings (normal games are all self-play, no delay or smoothing) from the tournament winner,
    # no time limit: run with a huge --updates and stop it by hand, the checkpoints are kept
    "long": ["--split", "0.4,0.2,0.2,0.2", "--shot_reward", "0.5", "--bank_reward", "0.1", "--self_play", "1",
               "--lr", "2e-4", "--trap_rounds", "0.3", "--bank_goal_reward", "5", "--control_reward", "1.5",
               "--jitter_penalty", "-0.02", "--goal_speed_reward", "0", "--reset_std", "0.3",
               "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
               "--resume", os.path.join(HERE, "checkpoints", "saved", "best_2026-12-27_tournament_attack_seed2.pt")],
    # Round 25: the table, puck and mallets are now the CAD's sizes (narrower table, smaller mallets, rounded corners).
    # "long" settings from the tournament winner for 3 hours, with a bigger self-play pool so it forgets less and more
    # action noise to re-explore. Run with --puck_max_speed 1772
    "cad": ["--split", "0.4,0.2,0.2,0.2", "--minutes", "180", "--shot_reward", "0.5", "--bank_reward", "0.1", "--self_play", "1",
               "--pool_size", "100", "--lr", "2e-4", "--trap_rounds", "0.3", "--bank_goal_reward", "5", "--control_reward", "1.5",
               "--jitter_penalty", "-0.02", "--goal_speed_reward", "0", "--reset_std", "0.4",
               "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
               "--resume", os.path.join(HERE, "checkpoints", "saved", "best_2026-12-27_tournament_attack_seed2.pt")],
    # Round 26: "cad" again with the mallet acceleration raised to 50 m/s^2 (MALLET_ACCELERATION), from the best model
    # of the first 18 minutes of "cad". Run with --puck_max_speed 1772
    "cad50": ["--split", "0.4,0.2,0.2,0.2", "--minutes", "180", "--shot_reward", "0.5", "--bank_reward", "0.1", "--self_play", "1",
               "--pool_size", "100", "--lr", "2e-4", "--trap_rounds", "0.3", "--bank_goal_reward", "5", "--control_reward", "1.5",
               "--jitter_penalty", "-0.02", "--goal_speed_reward", "0", "--reset_std", "0.4",
               "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
               "--resume", os.path.join(HERE, "checkpoints", "saved", "cad_2026-12-30_seed1_accel20.pt")],
    # Round 27: the "cad50" model shook (it reversed direction on a third of its decisions), so: acceleration down to
    # 40 m/s^2, a 50 ms filter on its commands, 3x the jitter penalty and 2x the move penalty. From the "cad50" winner.
    # Run with --puck_max_speed 1772
    "calm": ["--split", "0.4,0.2,0.2,0.2", "--minutes", "120", "--shot_reward", "0.5", "--bank_reward", "0.1", "--self_play", "1",
             "--pool_size", "100", "--lr", "2e-4", "--trap_rounds", "0.3", "--bank_goal_reward", "5", "--control_reward", "1.5",
             "--jitter_penalty", "-0.06", "--move_penalty", "-0.01", "--action_smoothing", "50", "--goal_speed_reward", "0",
             "--reset_std", "0.35", "--eval_opponents", "passive,wanderer,chaser,attacker,goalie",
             "--resume", os.path.join(HERE, "checkpoints", "saved", "cad50_2026-12-30_winner_seed0.pt")],
}
OPPONENTS = ("passive", "wanderer", "chaser", "attacker", "goalie")

# Not the seeds the trainer evaluates on (10000+), since those already picked the best policy
SCORE_SEED = 50_000


def train(name, seed, args):
    run = f"{name}_seed{seed}"
    if os.path.exists(os.path.join(args.folder, f"{run}.pt")):
        print(f"{run}: already trained, skipped", flush=True)
        return True

    command = [
        sys.executable, os.path.join(HERE, "ppo_trainer_v2.py"),
        "--out", f"{run}.pt", "--seed", str(seed), "--updates", str(args.updates),
        "--opponent", args.opponent, "--puck_max_speed", str(args.puck_max_speed),
    ] + VARIANTS[name]
    print(f"{run}: training", flush=True)
    with open(os.path.join(args.folder, f"{run}.log"), "w") as log:
        # One thread per run, the networks are tiny so running several at once is faster
        result = subprocess.run(command, cwd=args.folder, stdout=log, stderr=subprocess.STDOUT, env={**os.environ, "OMP_NUM_THREADS": "1"})
    print(f"{run}: {'done' if result.returncode == 0 else 'FAILED, see ' + run + '.log'}", flush=True)
    return result.returncode == 0


# Plays full rounds without exploration noise, returns goals scored and conceded
def score(path, opponent, rounds, puck_max_speed):
    import torch

    import simulation
    from policy import ActorCritic

    simulation.PUCK_MAX_SPEED = puck_max_speed
    simulation.PUCK_SPEED_SCALE = puck_max_speed
    policy = ActorCritic()
    policy.load_state_dict(torch.load(path))

    goals = conceded = 0
    for i in range(rounds):
        env = simulation.AirHockeyEnv(seed=SCORE_SEED + i, opponent=opponent)
        observation = env.reset()
        done = False
        while not done:
            with torch.no_grad():
                _, action, _, _ = policy.act(torch.tensor(observation, dtype=torch.float32), explore=False)
            for _ in range(simulation.ACTION_REPEAT):
                observation, _, terminated, truncated, _ = env.step(action)
                done = terminated or truncated
                if done:
                    break
        goals += env.robot_score
        conceded += env.user_score
    return goals, conceded


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--variants", default="old,new", help="Comma separated names from VARIANTS")
    parser.add_argument("--seeds", type=int, default=3, help="Runs per reward")
    parser.add_argument("--updates", type=int, default=1000)
    parser.add_argument("--opponent", default="mixed")
    parser.add_argument("--puck_max_speed", type=float, default=1000.0)
    parser.add_argument("--jobs", type=int, default=6, help="Runs trained at the same time")
    parser.add_argument("--rounds", type=int, default=100, help="Scoring rounds per opponent")
    parser.add_argument("--score_only", action="store_true")
    parser.add_argument("--folder", default=os.path.join(HERE, "checkpoints", "compare_runs"))
    args = parser.parse_args()
    args.folder = os.path.abspath(args.folder)
    os.makedirs(args.folder, exist_ok=True)

    runs = [(name, seed) for seed in range(args.seeds) for name in args.variants.split(",")]
    all_trained = True
    if not args.score_only:
        with ThreadPoolExecutor(args.jobs) as pool:
            all_trained = all(list(pool.map(lambda run: train(*run, args), runs)))

    print(f"\ngoals scored-conceded over {args.rounds} rounds, best policy of each run")
    print(f"{'run':12s}" + "".join(f"{opponent:>12s}" for opponent in OPPONENTS) + f"{'difference':>12s}")
    for name, seed in sorted(runs):
        run = f"{name}_seed{seed}"
        # The trainer writes <run>.pt only at the end, so a half-finished run is not scored
        if not os.path.exists(os.path.join(args.folder, f"{run}.pt")):
            print(f"{run:12s}  not trained")
            continue
        best = os.path.join(args.folder, f"{run}_best.pt")
        path = best if os.path.exists(best) else os.path.join(args.folder, f"{run}.pt")
        results = [score(path, opponent, args.rounds, args.puck_max_speed) for opponent in OPPONENTS]
        difference = sum(goals - conceded for goals, conceded in results)
        print(f"{run:12s}" + "".join(f"{f'{goals}-{conceded}':>12s}" for goals, conceded in results) + f"{difference:>+12d}", flush=True)

    return 0 if all_trained else 1


if __name__ == "__main__":
    raise SystemExit(main())
