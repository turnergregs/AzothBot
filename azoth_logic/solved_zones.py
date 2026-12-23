"""Which colour each island of a solved look takes, when its fill asks for more
than the field's sign: the mirror rules, and the main colour's share.

A port of the game's SolvedZones (azoth repo, scripts/helpers/solved_zones.gd,
docs/SOLVED_ART_PLAN.md § 2b), kept in its order throughout: islands, groups and
every tie go by pixel order, so both sides colour a look the same.

The answer is a zone map on the solve's grid, every pixel its nearest island's
colour, which solved_art.SolvedField.zone reads as the shader's art_zone_map.
"""
from __future__ import annotations

import numpy as np

MIRROR_RULES = ("mirror", "mirror_inverted")
SIGN_RULES = ("sign", "sign_inverted") + MIRROR_RULES
NEAR = 4
BALANCE_WEIGHT = 4.0


def main_of(fill) -> float:
    """The main colour's share `fill` asks for, or -1 for the natural colours."""
    value = fill.get("main") if isinstance(fill, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return -1.0
    return min(max(float(value), 0.0), 1.0)


def needed(fill) -> bool:
    """Whether `fill` needs a zone map: a mirror rule, or a share on a sign rule."""
    if not isinstance(fill, dict):
        return False
    rule = str(fill.get("base", "sign"))
    return rule in MIRROR_RULES or (rule in SIGN_RULES and main_of(fill) >= 0.0)


def zone_map(field: np.ndarray, grid: int, cut: float, fill: dict, turns: int,
             mirrored: bool, lead_flipped: bool) -> np.ndarray | None:
    """The zone map (grid * grid, 1.0 main, 0.0 base) for a base `field` whose ink
    is |field| >= cut, or None when the fill needs none. `mirrored` is whether the
    solve was, `lead_flipped` whether the lead mode is a flipped one."""
    if not needed(fill):
        return None
    rule = str(fill.get("base", "sign"))
    mirror, inverted, main = rule in MIRROR_RULES, rule.endswith("_inverted"), main_of(fill)
    size = grid * grid
    zones = np.zeros(size)
    values = [float(v) for v in field]
    island, area, positive, x_sum, y_sum = _islands(values, grid, cut)
    count = len(area)
    if count == 0:
        return zones
    near, steps = _nearest(island, grid)

    parent = list(range(count))
    if mirror and mirrored:
        for p in range(size):
            if island[p] < 0:
                continue
            row, col = divmod(p, grid)
            m = row * grid + (grid - 1 - col)
            if island[m] >= 0:
                _union(parent, island[p], island[m])
    if mirror and turns > 1:
        for i, centre in enumerate(_centre_pixels(island, count, x_sum, y_sum, area, grid)):
            q = _turned_pixel(centre, grid, 2.0 * np.pi / turns)
            if q >= 0 and near[q] >= 0 and steps[q] <= NEAR:
                _union(parent, i, near[q])
    root_group: dict = {}
    group_of = [root_group.setdefault(_find(parent, i), len(root_group)) for i in range(count)]
    groups = len(root_group)

    # Natural colours: a group takes its first island's sign, times its side of
    # the axis for a flipped lead under a mirror rule.
    flip_sides = mirror and mirrored and lead_flipped
    colours: list = [None] * groups
    group_area = [0.0] * groups
    for i in range(count):
        g = group_of[i]
        group_area[g] += area[i]
        if colours[g] is None:
            left = x_sum[i] / area[i] < (grid - 1) * 0.5
            colours[g] = positive[i] != (flip_sides and left)

    if main >= 0.0:
        # Balanced before the swap, so Invert keeps the share.
        _balance(colours, group_area, _clashes(near, steps, group_of, grid),
                 1.0 - main if inverted else main)
    for p in range(size):
        if near[p] >= 0 and colours[group_of[near[p]]] != inverted:
            zones[p] = 1.0
    return zones


def _neighbours(c: int, grid: int):
    """Left, right, up, down of pixel `c`, in the game's order."""
    x = c % grid
    if x > 0:
        yield c - 1
    if x < grid - 1:
        yield c + 1
    if c >= grid:
        yield c - grid
    if c + grid < grid * grid:
        yield c + grid


def _islands(field: list, grid: int, cut: float):
    """Same-sign 4-connected pixels at or above `cut`, numbered in pixel order:
    (island per pixel or -1, area, positive, x_sum, y_sum)."""
    island = [-1] * len(field)
    area, positive, x_sum, y_sum = [], [], [], []
    for start, value in enumerate(field):
        if island[start] >= 0 or abs(value) < cut:
            continue
        number, up = len(area), value > 0.0
        cells = xs = ys = 0
        stack = [start]
        island[start] = number
        while stack:
            c = stack.pop()
            cells += 1
            xs += c % grid
            ys += c // grid
            for n in _neighbours(c, grid):
                if island[n] < 0 and abs(field[n]) >= cut and (field[n] > 0.0) == up:
                    island[n] = number
                    stack.append(n)
        area.append(cells)
        positive.append(up)
        x_sum.append(float(xs))
        y_sum.append(float(ys))
    return island, area, positive, x_sum, y_sum


def _nearest(island: list, grid: int):
    """Every pixel's nearest island by 4-neighbour steps (ties to the first
    reached), and how many steps."""
    near = list(island)
    steps = [0] * len(island)
    queue = [p for p, i in enumerate(island) if i >= 0]
    for c in queue:  # grows as it is walked
        for n in _neighbours(c, grid):
            if near[n] < 0:
                near[n] = near[c]
                steps[n] = steps[c] + 1
                queue.append(n)
    return near, steps


def _centre_pixels(island, count, x_sum, y_sum, area, grid) -> list:
    """Each island's pixel nearest its centroid (the first on a tie)."""
    best, best_distance = [0] * count, [float("inf")] * count
    for p, i in enumerate(island):
        if i < 0:
            continue
        dy = p // grid - y_sum[i] / area[i]
        dx = p % grid - x_sum[i] / area[i]
        d = dx * dx + dy * dy
        if d < best_distance[i]:
            best_distance[i], best[i] = d, p
    return best


def _turned_pixel(p: int, grid: int, angle: float) -> int:
    """The pixel `p` lands nearest when turned round the grid's middle, or -1."""
    row, col = divmod(p, grid)
    half = grid * 0.5
    x, y = col + 0.5 - half, row + 0.5 - half
    c, s = np.cos(-angle), np.sin(-angle)
    tc, tr = int(np.floor(x * c - y * s + half)), int(np.floor(x * s + y * c + half))
    return tr * grid + tc if 0 <= tc < grid and 0 <= tr < grid else -1


def _clashes(near, steps, group_of, grid) -> dict:
    """{(group, group): how long their nearest regions meet, near both}."""
    weights: dict = {}
    size = len(near)
    for p in range(size):
        if near[p] < 0 or steps[p] > NEAR:
            continue
        for q in (p + 1 if p % grid < grid - 1 else -1, p + grid if p + grid < size else -1):
            if q < 0 or near[q] < 0 or steps[q] > NEAR:
                continue
            a, b = group_of[near[p]], group_of[near[q]]
            if a != b:
                pair = (min(a, b), max(a, b))
                weights[pair] = weights.get(pair, 0) + 1
    return weights


def _balance(colours: list, group_area: list, weights: dict, target: float) -> None:
    """Recolours groups toward `target` (the main share), one at a time, each time
    the change that lowers the cost most, until none does."""
    groups, total = len(colours), sum(group_area)
    links: list = [[] for _ in range(groups)]
    for (a, b), w in weights.items():
        links[a].append((b, float(w)))
        links[b].append((a, float(w)))
    all_weight = max(float(sum(weights.values())), 1.0)
    main_area = sum(a for a, main in zip(group_area, colours) if main)
    for _ in range(groups * 4):
        off = abs(main_area / total - target)
        best, best_gain = -1, 1e-9
        for g in range(groups):
            moved = main_area + (-group_area[g] if colours[g] else group_area[g])
            gain = BALANCE_WEIGHT * (off - abs(moved / total - target))
            for other, w in links[g]:
                gain += (w if colours[other] == colours[g] else -w) / all_weight
            if gain > best_gain:
                best, best_gain = g, gain
        if best < 0:
            return
        main_area += -group_area[best] if colours[best] else group_area[best]
        colours[best] = not colours[best]


def _find(parent: list, i: int) -> int:
    while parent[i] != i:
        parent[i] = parent[parent[i]]
        i = parent[i]
    return i


def _union(parent: list, a: int, b: int) -> None:
    ra, rb = _find(parent, a), _find(parent, b)
    if ra != rb:
        parent[max(ra, rb)] = min(ra, rb)
