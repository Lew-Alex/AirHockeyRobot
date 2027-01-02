"""Watch or score the trained network in MuJoCo.

    python play.py checkpoints/best.pt                 # window, what the camera sees
    python play.py checkpoints/best.pt --score 200     # no window, plays until 200 goals
    python play.py teacher                             # the teacher instead, to compare
"""

import argparse

import numpy as np
import torch

from teacher import DEFAULT_TEACHER, Teacher
from collect import student_action
from model import HEIGHT, WIDTH, AirHockeyNet
from world import World


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("model", help="a checkpoint from train.py, or 'teacher'")
    parser.add_argument("--teacher", default=DEFAULT_TEACHER, help="also plays the opponent")
    parser.add_argument("--score", type=int, default=0, help="play until this many goals, without a window")
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()

    world = World(Teacher(args.teacher), seed=args.seed, randomize=False)
    net = None
    if args.model != "teacher":
        net = AirHockeyNet()
        net.load_state_dict(torch.load(args.model, map_location="cpu")["model"])
        net.eval()

    def act():
        if net is None:
            return world.teacher_action(), None
        frames, mallet, _ = world.observe()
        return student_action(net, frames, mallet, "cpu"), frames[-1]

    if args.score:
        decisions = 0
        while sum(world.score) < args.score and decisions < args.score * 300:
            world.step(act()[0])
            decisions += 1
        print(f"network {world.score[0]} - {world.score[1]} opponents, {decisions / 15 / 60:.1f} minutes of play")
        return

    import pygame

    pygame.init()
    screen = pygame.display.set_mode((WIDTH * 3, HEIGHT * 3))
    pygame.display.set_caption("End-to-end network (Esc to quit)")
    font = pygame.font.Font(None, 30)
    clock = pygame.time.Clock()
    while not any(e.type == pygame.QUIT or (e.type == pygame.KEYDOWN and e.key == pygame.K_ESCAPE)
                  for e in pygame.event.get()):
        action, frame = act()
        if frame is None:
            frame = world.observe()[0][-1]
        world.step(action)
        image = pygame.surfarray.make_surface(np.ascontiguousarray(frame.swapaxes(0, 1)))
        screen.blit(pygame.transform.smoothscale(image, screen.get_size()), (0, 0))
        screen.blit(font.render(f"{world.score[0]} - {world.score[1]}", True, (255, 255, 255)), (12, 10))
        pygame.display.flip()
        clock.tick(15)
    pygame.quit()


if __name__ == "__main__":
    main()
