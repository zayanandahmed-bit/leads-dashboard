"""Compare the planner with every possible answer on small random maps. Run: python3 test_planner.py"""
import itertools
import math
import random
import time

from planner import plan, walk

rng = random.Random(7)
worse = short = bad = 0
t0 = time.time()
N = 60
for case in range(N):
    n = rng.randint(4, 7)
    pts = [(rng.random() * 12, rng.random() * 12) for _ in range(n + 1)]
    back = rng.random() < .6
    if back:
        pts.append(pts[0])
    d = [[math.dist(a, b) * (1 + .15 * rng.random()) for b in pts] for a in pts]
    m = [[x * 2.4 for x in row] for row in d]
    wins = [None] + [None if rng.random() < .5 else [[rng.choice([0, 1020, 1080]), rng.choice([1110, 1200, 1380])]] for _ in range(n)] + ([None] if back else [])
    end = n + 1 if back else None
    ms, mk, un = rng.randint(2, n), rng.choice([None, 15, 25, 40]), rng.choice([None, 1140, 1230])
    got = plan(d, m, wins, 1050, 15, end, ms, mk, un, budget=.25)
    best = (0, 0)
    for k in range(1, ms + 1):
        for o in itertools.permutations(range(1, n + 1), k):
            r = walk(list(o), d, m, wins, 1050, 15, end)
            if r and (mk is None or r[0] <= mk) and (un is None or r[1] <= un):
                best = max(best, (k, -r[0]))
    r = walk(got, d, m, wins, 1050, 15, end)
    if got and (r is None or (mk and r[0] > mk + 1e-6) or (un and r[1] > un + 1e-6) or len(set(got)) != len(got) or len(got) > ms):
        bad += 1
    if len(got) < best[0]:
        short += 1
    elif got and r[0] > -best[1] + 1e-6:
        worse += 1
print(f"{N} small maps: rule broken {bad}, fewer places than possible {short}, longer than the best {worse}, {time.time() - t0:.0f}s")
assert not bad and short <= 1 and worse <= 2
