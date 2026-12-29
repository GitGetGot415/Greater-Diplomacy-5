"""Find when a captured pixel changes its owner, so that a capture spreads over the map.

History stores one map for each turn. The spread shows a likely direction from
the border of the new owner. Without such a border, it starts at the side where
the units entered.

Smooth borders do not stop at each turn. A border that moves for several turns
speeds up during its first turn and slows down during its last turn, so on the
turns between them it can be up to half a turn from its recorded place.
"""

import numpy as np

_STRAIGHT = ((1, 0), (-1, 0), (0, 1), (0, -1))
_DIAGONAL = ((1, 1), (1, -1), (-1, 1), (-1, -1))
#: The start, the end, and the speeds there of a capture that starts and stops in its own turn.
SINGLE_TURN = (0, 1, 0, 0)
#: The points of a speed curve. More points than the steps of a spread show no corners.
CURVE_POINTS = 257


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


def _joints(links):
    """Join linked groups into (earlier groups, later groups). A border moves on between them without a stop."""
    joints = []
    for earlier, later in links:
        touching = [joint for joint in joints if earlier in joint[0] or later in joint[1]]
        joints = [joint for joint in joints if joint not in touching]
        joints.append(({earlier}.union(*(joint[0] for joint in touching)), {later}.union(*(joint[1] for joint in touching))))
    return joints


def _turns_moved(joints):
    """Count the turns that the border moved before each joint. Of joined groups, the one with the fewest turns counts."""
    moved, counts = {}, []
    for turn in joints:
        counts.append([1 + min(moved.get(group, 0) for group in earlier) for earlier, _later in turn])
        moved = {group: count for (_earlier, later), count in zip(turn, counts[-1]) for group in later}
    return counts


def smooth_timings(links, areas):
    """Return {group: (start, end, start speed, end speed)} for each turn. Other groups have SINGLE_TURN.

    links has the pairs (group, group on the next turn) of each two turns that
    follow each other, where the second capture continues the first one. areas
    has {group: pixels} for each turn. Times are in turns from the start of the
    turn of the group. A speed of 1 moves through the full group in one turn.
    """
    joints = [_joints(pairs) for pairs in links]
    before = _turns_moved(joints)
    after = _turns_moved([[(later, earlier) for earlier, later in turn] for turn in reversed(joints)])[::-1]
    timings = [{} for _ in range(len(links) + 1)]
    for turn, (turn_joints, *counts) in enumerate(zip(joints, before, after)):
        for (earlier, later), moved, left in zip(turn_joints, *counts):
            # A border at full speed after one turn, until one turn before its end, is here at this time.
            shift = (left - moved) / (2 * (left + moved))
            speed = (left + moved) / (left + moved - 1)
            # A border has the same speed on the map on both sides of a joint, so it is slower for a larger group.
            smallest = min([areas[turn][group] for group in earlier] + [areas[turn + 1][group] for group in later])
            for group in earlier:
                start, _end, start_speed, _end_speed = timings[turn].get(group, SINGLE_TURN)
                timings[turn][group] = start, 1 + shift, start_speed, speed * (smallest / areas[turn][group]) ** 0.5
            for group in later:
                timings[turn + 1][group] = shift, 1, speed * (smallest / areas[turn + 1][group]) ** 0.5, 0
    return timings


def smooth_delays(delays, timing):
    """Move the delays of one group to a curve that starts and ends at the times and speeds of its timing."""
    start, end, start_speed, end_speed = timing
    length = end - start
    # A cubic curve with an end that is more than three times as steep as its mean would go back.
    first, last = min(start_speed * length, 3), min(end_speed * length, 3)
    time = np.linspace(0, 1, CURVE_POINTS)
    moved = time ** 2 * (3 - 2 * time) + first * time * (1 - time) ** 2 - last * time ** 2 * (1 - time)
    return start + length * np.interp(delays, moved, time)
