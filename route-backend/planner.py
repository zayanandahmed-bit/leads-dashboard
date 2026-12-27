"""Pick and order the places to visit: as many as possible, on as little petrol as possible.

plan(dist, mins, stops, ...) works on road-distance and time tables where index 0 is the start,
1..n are the places and, when the trip has a set finish, the last index is that finish."""
import random
import time

EPS = 1e-6


def walk(order, dist, mins, wins, depart, visit, end):
    """(km, finish time, arrivals) for visiting `order`, or None if some place is shut when we get there."""
    km, t, at, arr = 0.0, depart, 0, []
    for i in order:
        km += dist[at][i]
        t += mins[at][i]
        w = wins[i]
        if w is not None:
            ok = False
            for a, b in w:
                if t <= b - min(visit, 10):          # still open long enough to talk to someone
                    if t < a:
                        if a - t > 20:               # would stand outside for more than 20 minutes
                            break
                        t = a
                    ok = True
                    break
            if not ok:
                return None
        arr.append(t)
        t += visit
        at = i
    if end is not None and order:
        km += dist[at][end]
        t += mins[at][end]
    return km, t, arr


def plan(dist, mins, wins, depart, visit, end=None, max_stops=10, max_km=None, until=None, keep=(), budget=2.0, seed=1):
    """Best order found. `keep` = places that must stay in the route."""
    n = len(dist)
    places = [i for i in range(1, n) if i != end]
    rng = random.Random(seed)
    stop_at = time.time() + budget

    def fits(order):
        r = walk(order, dist, mins, wins, depart, visit, end)
        if r is None or (max_km is not None and r[0] > max_km + EPS) or (until is not None and r[1] > until + EPS):
            return None
        return r

    def insert_best(order, pool):
        """Add the place that costs the fewest extra km, at its cheapest position."""
        best = None
        cands = []
        for i in pool:
            for p in range(len(order) + 1):
                a = order[p - 1] if p else 0
                b = order[p] if p < len(order) else end
                extra = dist[a][i] + (dist[i][b] - dist[a][b] if b is not None else 0)
                cands.append((extra, i, p))
        cands.sort()
        for extra, i, p in cands:
            new = order[:p] + [i] + order[p:]
            if fits(new):
                best = new
                break
        return best

    def fill(order):
        while len(order) < max_stops:
            inside = set(order)
            new = insert_best(order, [i for i in places if i not in inside])
            if new is None:
                break
            order = new
        return order

    def tidy(order):
        """Shorten the order: reverse a stretch, or move up to three places elsewhere."""
        cur = fits(order)
        if cur is None:
            return order
        km = cur[0]
        better = True
        while better and time.time() < stop_at + 1:
            better = False
            L = len(order)
            for i in range(L):
                for j in range(i + 1, L):
                    new = order[:i] + order[i:j + 1][::-1] + order[j + 1:]
                    r = fits(new)
                    if r and r[0] < km - EPS:
                        order, km, better = new, r[0], True
            for size in (1, 2, 3):
                for i in range(L - size + 1):
                    piece, rest = order[i:i + size], order[:i] + order[i + size:]
                    for p in range(len(rest) + 1):
                        if p == i:
                            continue
                        new = rest[:p] + piece + rest[p:]
                        r = fits(new)
                        if r and r[0] < km - EPS:
                            order, km, better = new, r[0], True
                            break
                    if better:
                        break
                if better:
                    break
        return order

    def value(order):
        r = fits(order)
        return (-1, 0) if r is None else (len(order), -r[0])

    base = []
    for i in keep:                                   # the fixed ones first, each where it costs least
        new = insert_best(base, [i])
        if new is None:
            return None
        base = new
    must = set(keep)

    near = sorted(places, key=lambda i: dist[0][i])
    crowd = sorted(places, key=lambda i: dist[0][i] + 2 * sum(sorted(dist[i][j] for j in places if j != i)[:max(1, max_stops - 1)]))
    seeds = [None] + near[:6] + crowd[:14]
    best = tidy(fill(list(base)))
    for s in seeds[1:]:
        if time.time() > stop_at:
            break
        if s in must:
            continue
        o = insert_best(list(base), [s])
        if o is None or len(o) > max_stops:
            continue
        o = tidy(fill(o))
        if len(o) < max_stops:
            o = tidy(fill(o))
        if value(o) > value(best):
            best = o
    # Take a few places out and refill, keeping any improvement, until the time is up.
    while time.time() < stop_at and best:
        free = [i for i in best if i not in must]
        if not free:
            break
        k = min(len(free), rng.randint(1, max(1, min(4, len(free)))))
        if rng.random() < .5:
            out = set(rng.sample(free, k))
        else:
            p = rng.randrange(len(free))
            out = set(free[p:p + k])
        o = [i for i in best if i not in out]
        if fits(o) is None:
            continue
        ban = set(rng.sample(sorted(out), rng.randint(0, len(out))))
        inside = set(o)
        while len(o) < max_stops:
            pool = [i for i in places if i not in inside and i not in ban]
            new = insert_best(o, pool)
            if new is None:
                break
            o = new
            inside = set(o)
        o = tidy(o)
        if value(o) > value(best):
            best = o
    return best
