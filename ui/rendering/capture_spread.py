"""Find when a captured pixel changes its owner, so that a capture spreads over the map.

History stores one map for each turn. The spread shows a likely direction from
the border of the new owner. Without such a border, it starts at the side where
the units entered.

Smooth borders do not stop at each turn. Each country has one front, and its
position is a mix of its places on several turns. A border is then not always at
its recorded place, but within MAX_SHIFT turns.
"""

import math

import numpy as np

_STRAIGHT = ((1, 0), (-1, 0), (0, 1), (0, -1))
_DIAGONAL = ((1, 1), (1, -1), (-1, 1), (-1, -1))
#: The most turns that a smooth border can be before or after its recorded time. More turns look smoother.
MAX_SHIFT = 2
#: How far from a captured pixel to look for the front of a country, in map pixels.
FRONT_REACH = 48
#: The times in each turn at which the position of a smooth front is calculated.
TIMES_PER_TURN = 20


class SlotPixels:
    """List the pixels of any province slot quickly. Building this once reads the full map."""

    def __init__(self, slots, slot_count):
        flat = slots.ravel()
        # NumPy sorts 16-bit slots with a radix sort, so this stays quick on large maps.
        self.order = np.argsort(flat, kind="stable").astype(np.int32)
        self.ends = np.cumsum(np.bincount(flat, minlength=slot_count))
        self.counts = np.diff(self.ends, prepend=0)
        self.height = slots.shape[1]

    def of(self, slots):
        """Return (xs, ys) of every pixel in these slots."""
        parts = [self.order[(self.ends[slot - 1] if slot else 0):self.ends[slot]] for slot in slots]
        pixels = np.concatenate(parts) if parts else self.order[:0]
        return np.divmod(pixels.astype(np.intp), self.height)


def _moved(xs, ys, step, shape, loop_map):
    """Move pixels by one step. Return them with a mask of those that stay on the map."""
    width, height = shape
    xs, ys = xs + step[0], ys + step[1]
    inside = (ys >= 0) & (ys < height)
    if loop_map:
        xs %= width
    else:
        inside &= (xs >= 0) & (xs < width)
    return np.clip(xs, 0, width - 1), np.clip(ys, 0, height - 1), inside


def _steps_from(seeds, links):
    """Count the steps from the seeds to each pixel. Return -1 where no path exists."""
    steps = np.full(len(seeds), -1, dtype=np.int32)
    order = np.empty(len(seeds), dtype=np.int32)
    front = np.flatnonzero(seeds)
    steps[front] = 0
    step = 0
    while len(front):
        step += 1
        # Diagonal steps on every second round make the front round, not a diamond.
        reached = np.concatenate([link[front] for link in (links[:4] if step % 2 else links)])
        reached = reached[reached >= 0]
        reached = reached[steps[reached] < 0]
        steps[reached] = step
        # Keep each pixel once.
        numbers = np.arange(len(reached), dtype=np.int32)
        order[reached] = numbers
        front = reached[order[reached] == numbers]
    return steps


def _group_origins(xs, ys, groups, seeds, width, loop_map):
    """Return one start point per group: a pixel where the spread starts, or else the middle."""
    count = int(groups.max()) + 1
    first_x, first_y = np.zeros(count, dtype=np.int64), np.zeros(count, dtype=np.int64)
    first_x[groups], first_y[groups] = xs, ys
    sizes = np.maximum(np.bincount(groups, minlength=count), 1)
    # Measure from one pixel of the group, so a group across the map edge keeps its middle.
    from_first = _across(xs - first_x[groups], width, loop_map)
    origin_x = first_x + np.bincount(groups, from_first, count) / sizes
    origin_y = np.bincount(groups, ys, count) / sizes
    origin_x[groups[seeds]], origin_y[groups[seeds]] = xs[seeds], ys[seeds]
    return origin_x, origin_y


def _across(distance, width, loop_map):
    """The shorter way around a looping map."""
    return (distance + width / 2) % width - width / 2 if loop_map else distance


def capture_delays(slots, captured, old_owner, new_owner, group, loop_map, entries=()):
    """Return the share of the turn, between 0 and 1, after which each pixel changes its owner.

    slots holds the province slot of each pixel. captured is (xs, ys) of the
    pixels in captured provinces. The other arrays have one value for each slot.
    The owners are numbers. group is 0 for land that stays, and one number for
    neighboring provinces that the same country captured. entries has pairs of a
    captured slot and the slot that its units came from. A group that does not
    touch land of its new owner starts there. Other pixels have no delay (NaN).
    """
    delays = np.full(slots.shape, np.nan, dtype=np.float32)
    xs, ys = captured
    if not len(xs):
        return delays
    own_slots = slots[xs, ys]
    groups, owners = group[own_slots].astype(np.intp), new_owner[own_slots]
    numbers = np.full(slots.shape, -1, dtype=np.int32)
    numbers[xs, ys] = np.arange(len(xs), dtype=np.int32)

    links = []
    seeds, entered = np.zeros((2, len(xs)), dtype=bool)
    # One number for each pair of slots. Two 32-bit slots need 64 bits.
    entry_numbers = [first * len(group) + second for first, second in entries]
    for step in _STRAIGHT + _DIAGONAL:
        near_x, near_y, inside = _moved(xs, ys, step, slots.shape, loop_map)
        link = np.where(inside, numbers[near_x, near_y], -1)
        link[(link >= 0) & (groups[link] != groups)] = -1
        links.append(link)
        if step in _STRAIGHT:
            near_slots = slots[near_x, near_y]
            seeds |= inside & (group[near_slots] == 0) & (old_owner[near_slots] == owners)
            if entry_numbers:
                entered |= inside & np.isin(own_slots.astype(np.int64) * len(group) + near_slots, entry_numbers)
    has_border = np.zeros(int(groups.max()) + 1, dtype=bool)
    has_border[groups[seeds]] = True
    seeds |= entered & ~has_border[groups]
    distance = _steps_from(seeds, links).astype(np.float32)

    # An island has no path from the border, and some land changes its owner without units. It grows from one point.
    apart = distance < 0
    if apart.any():
        origin_x, origin_y = _group_origins(xs, ys, groups, seeds, slots.shape[0], loop_map)
        across = _across(xs - origin_x[groups], slots.shape[0], loop_map)
        distance[apart] = np.hypot(across, ys - origin_y[groups])[apart]
    longest = np.zeros(int(groups.max()) + 1, dtype=np.float32)
    np.maximum.at(longest, groups, distance)
    # Half a step before the first change and after the last one keeps the recorded turns exact.
    delays[xs, ys] = (distance + 0.5) / (longest[groups] + 1)
    return delays


def turn_weights(times, last_turn):
    """Return (turns, weights), where weights has how much each of these recorded turns counts at each time.

    A value that follows these weights has no sudden change of speed or
    direction. On turn 0 and last_turn it is exactly the recorded value.
    """
    reach = MAX_SHIFT + 1
    turns = np.arange(math.floor(times.min()) - reach, math.ceil(times.max()) + reach + 1)
    # A cubic B-spline, which is zero from two of its steps away.
    steps = np.abs(times[:, None] - turns) * 2 / reach
    weights = np.where(steps < 1, 4 - 6 * steps ** 2 + 3 * steps ** 3, np.maximum(2 - steps, 0) ** 3)
    weights /= weights.sum(axis=1, keepdims=True)
    # Values continue in a straight line past the first and the last turn, which keeps these two exact.
    outside = np.maximum(-turns, turns - last_turn)
    for column in np.argsort(-outside, kind="stable")[:np.count_nonzero(outside > 0)]:
        edge = 0 if turns[column] < 0 else last_turn
        weights[:, edge - turns[0]] += 2 * weights[:, column]
        weights[:, 2 * edge - turns[column] - turns[0]] -= weights[:, column]
    return turns[outside <= 0], weights[:, outside <= 0]


def _distances(mask, columns, rows):
    """Return the distance from each of these pixels to the mask, up to FRONT_REACH.

    The mask has at least FRONT_REACH columns on both sides of the pixels.
    """
    height = mask.shape[1]
    ys = np.arange(height, dtype=np.float32)
    along = np.where(mask, np.float32(0), np.float32(2 * height + FRONT_REACH))
    down = np.minimum.accumulate(along - ys, axis=1) + ys
    up = np.minimum.accumulate((along + ys)[:, ::-1], axis=1)[:, ::-1] - ys
    squares = np.minimum(np.minimum(down, up), FRONT_REACH).ravel() ** 2
    places = columns * height + rows
    nearest = squares[places]
    for shift in range(1, FRONT_REACH + 1):
        if shift ** 2 >= nearest.max():
            break
        for place in (places - shift * height, places + shift * height):
            np.minimum(nearest, squares[place] + np.float32(shift ** 2), out=nearest)
    return np.sqrt(nearest)


def front_delays(slots, captured, delays, turn, last_turn, owned, land, loop_map):
    """Return the time when the smooth front of the new owner passes each pixel of one captured group.

    captured is (xs, ys) and delays has the result of capture_delays for them.
    owned(turn) tells for each slot whether the new owner has it on that turn,
    and land tells which slots are land. Times are in turns from the turn of the
    capture.
    """
    xs, ys = captured
    width, height = slots.shape
    times = np.linspace(-MAX_SHIFT, 1 + MAX_SHIFT, (2 * MAX_SHIFT + 1) * TIMES_PER_TURN + 1)
    times = np.clip(times, -turn, last_turn - turn)
    turns, weights = turn_weights(times + turn, last_turn)

    # Look only at the map around the group. The group can be on both sides of the map edge.
    columns = xs[0] + _across(xs - xs[0], width, loop_map).astype(np.intp)
    across = np.arange(columns.min() - FRONT_REACH, columns.max() + FRONT_REACH + 1)
    down = np.arange(max(0, ys.min() - FRONT_REACH), min(height, ys.max() + FRONT_REACH + 1))
    around = slots[np.ix_(across % width, down)]
    if not loop_map:
        # Slot 0 is no province.
        around[(across < 0) | (across >= width)] = 0
    columns, rows = columns - across[0], ys - down[0]
    present = np.zeros(len(land), dtype=bool)
    present[around] = True
    own_slots = slots[xs, ys]

    # The distance from the front: positive on land of the new owner, and negative before the front.
    # The front is between two pixels, so it is half a pixel closer than the nearest pixel on its other side.
    fronts = np.empty((len(turns), len(xs)), dtype=np.float32)
    known = {}
    for row, number in enumerate(turns.tolist()):
        has = owned(number)
        key = (has & present).tobytes()
        if key not in known:
            distance = np.empty(len(xs), dtype=np.float32)
            inside = has[own_slots]
            for side, sign, mask in ((inside, 1, land & ~has), (~inside, -1, has)):
                if side.any():
                    distance[side] = sign * (_distances(mask[around], columns[side], rows[side]) - 0.5)
            known[key] = distance
        fronts[row] = known[key]
    before, after = np.searchsorted(turns, (turn, turn + 1))
    if fronts[before].max() < -0.5:
        # The group does not touch land of its new owner. Keep the side where the units entered.
        fronts[:after], fronts[after:] = -delays, 1 - delays
    # Look at one capture only. The new owner can also have this land earlier, or lose it later.
    for row in range(before - 1, -1, -1):
        fronts[row] = np.where(fronts[row] > 0, fronts[row + 1], fronts[row])
    for row in range(after + 1, len(turns)):
        fronts[row] = np.where(fronts[row] < 0, fronts[row - 1], fronts[row])

    places = weights.astype(np.float32) @ fronts
    passed = places > 0
    passed[-1] = True
    first = np.maximum(passed.argmax(axis=0), 1)
    pixels = np.arange(len(xs))
    start, end = places[first - 1, pixels], places[first, pixels]
    share = np.clip(start / np.minimum(start - end, -1e-6), 0, 1)
    return times[first - 1] + (times[first] - times[first - 1]) * share
