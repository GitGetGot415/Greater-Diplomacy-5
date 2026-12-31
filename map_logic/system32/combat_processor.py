from data.state_access import world_for, session_for
import data.constants as c
from data import queries
from map_logic.actions import unit_actions
from map_logic.system32 import combat_rules, unit_events
from map_logic import tactical_campaign
from map_logic.territory import ownership
import random # Imported for the random tiebreaker
import copy
from collections import namedtuple

#: What one head-on clash left behind. `survivors1`/`survivors2` are everyone
#: still alive on each side, which is what tells a caller who died; `fought` is
#: the id()s of the units that were actually in the battle, which is what tells
#: it who has to stop here. The two differ whenever somebody crossed the same
#: edge without a war of their own.
MeetingResult = namedtuple("MeetingResult", "survivors1 survivors2 fought")

#: Which side of the suicide-charge probe in process_pinning is the charge. The
#: garrison is handed in first, so it is side 0 and the charge is side 1.
CHARGE_SIDE = 1


def apply_group_damage(total_atk, target_units, defense_bonus_fn=None, *, sources=None, tile=None, nation_data=None):
    """Distributes attack after health-scaled unit defense and flat bonuses.

    Fortification defense is a property of the tile, not the individual unit,
    so it must not be reduced when a unit is wounded.  The callback remains
    generic because it is also useful for other tile-wide defensive effects.
    """
    if not target_units: return
    # Simple distribution: Divide total attack by number of units
    damage_per_unit = total_atk / len(target_units)

    for u in target_units:
        defense_bonus = defense_bonus_fn(u) if defense_bonus_fn else 0
        actual_dmg = combat_rules.damage_after_defense(u, damage_per_unit, nation_data, defense_bonus)

        queries.apply_unit_health_loss(u, actual_dmg, sources=sources, tile=tile)

def apply_battle_volley(battle, nation_data, province=None, *, record_events=False):
    """Measure every shot before applying any damage. Return whether any shots fired."""
    defense_bonus = None
    if province is not None:
        def defense_bonus(unit):
            return queries.get_fort_defense_bonus(province, unit, nation_data, combat_active=True)

    shots = combat_rules.exchange(battle, nation_data, with_sources=record_events)
    tile = province["id"] if province is not None and record_events else None
    for targets, attack, *attribution in shots:
        sources = attribution[0] if attribution else None
        apply_group_damage(attack, targets, defense_bonus, sources=sources, tile=tile, nation_data=nation_data)
    return bool(shots)


def prepare_battle_aircraft(sides, nation_data, grounded_sides, *, context=None):
    """Apply ground exposure to the sides standing on land."""
    for index, units in enumerate(sides):
        opponents = None if len(sides) == 1 else [
            unit for other, side in enumerate(sides) if other != index for unit in side]
        queries.prepare_aircraft_for_ground_combat(units, nation_data, opponents, on_land=index in grounded_sides, context=context)


def fire_barrage(target_prov, guns, targets, nation_data):
    """One owner's guns shelling `targets` on `target_prov`.

    Every gun that aimed here contributes; unlike a stack fight this isn't
    capped by combat width, since each shot was ordered by hand.
    "bombard_attack" is a separate stat from melee "attack" (falls back to
    attack for any family that doesn't define it). Unit records do not hold it,
    so it comes from the library.
    """
    library = queries.get_unit_library(nation_data)
    profiles = {id(gun): queries.with_library_stats(gun, library) for gun in guns}
    for hit_targets, total_atk, sources in combat_rules.damage_shots(
            guns, targets, nation_data=nation_data, attack_field="bombard_attack", profiles=profiles,
            with_sources=True, province=target_prov):
        apply_group_damage(
            total_atk, hit_targets,
            lambda unit, province=target_prov: queries.get_fort_defense_bonus(
                province, unit, nation_data, combat_active=True),
            sources=sources, tile=target_prov["id"], nation_data=nation_data)


def barrage_can_fire(context, province, unit, target_id):
    """Whether a gun on `province` can still shell `target_id` this turn."""
    u_type = unit.get("type", "")
    bomb_range = queries.get_bombardment_range(u_type, context=context)
    # A field gun has nothing to stand on out at sea. Asked of the unit
    # rather than the tile because shore bombardment is a real order --
    # Battleships, Dreadnoughts and Carriers are all in
    # c.BOMBARDMENT_UNITS and fire from the water by design.
    afloat = (queries.is_water_province(province)
              and not (unit.get("naval_unit") or queries.is_naval_unit(u_type, context=context)))
    return (bomb_range > 0 and not afloat and target_id in queries.get_bombardment_targets(
        province, world_for(context).id_to_province, bomb_range))


def forecast_barrages(target_prov, guns_by_owner, nation_data):
    """{id(unit): health after the shelling} for the units on `target_prov`.

    fire_barrage run on copies, each owner's guns at every unit at war with
    that owner, as process_bombardments fires them. Deep copies, because
    damage reaches a carrier's cargo as well. The fort damage between volleys
    is left out.
    """
    units = list(target_prov.get("units", ()))
    copies = [copy.deepcopy(unit) for unit in units]
    for owner, guns in guns_by_owner.items():
        targets = [copied for copied in copies if queries.are_at_war(owner, copied.get("owner"), nation_data)]
        if targets:
            fire_barrage(target_prov, guns, targets, nation_data)
    return {id(unit): copied.get("health", 0) for unit, copied in zip(units, copies)}


def process_bombardments(context):
    """Resolves artillery fire on nearby tiles.

    Runs before movement, so a unit that walks away this turn still eats the
    shells first. Bombarding units hold position (they carry a BOMBARD order
    instead of a MOVE one) and take no return fire.
    """
    world_state = world_for(context)
    # Collect every barrage before resolving any of them so the damage is
    # simultaneous - two guns shelling each other's tiles both get to fire.
    barrages = {}
    firing_units = []

    for province in world_state.map_data.values():
        for unit in province.get("units", []):
            if queries.is_air_unit(unit, context=context):
                continue
            order = unit.get("order")
            if not isinstance(order, dict) or order.get("type") != "BOMBARD":
                continue

            target_id = order.get("target_id")
            # Drop the order if the gun can no longer make the shot
            if not barrage_can_fire(context, province, unit, target_id):
                unit["order"] = {"type": "MOVE", "path": []}
                continue

            barrages.setdefault(target_id, {}).setdefault(unit["owner"], []).append(unit)
            firing_units.append(unit)

    if not firing_units:
        return

    for target_id, guns_by_owner in barrages.items():
        target_prov = world_state.id_to_province.get(target_id)
        if not target_prov: continue

        for owner, guns in guns_by_owner.items():
            # A land artillery order against an enemy fort damages the fort
            # itself, even when the tile currently has no units to hit.  Each
            # artillery unit has its own BOMBARD order, so each one can remove
            # one level; damage stops naturally at level 0.
            target_owner = target_prov.get("owner")
            fort_hits = 0
            if (target_owner and queries.are_at_war(owner, target_owner,
                                                     world_state.nation_data)):
                fort_hits = sum(
                    not (gun.get("naval_unit")
                         or queries.is_naval_unit(gun.get("type", ""), context=context))
                    for gun in guns
                )

            targets = [u for u in target_prov.get("units", [])
                       if queries.are_at_war(owner, u.get("owner"), world_state.nation_data)]
            if not targets:
                # A valid bombardment can hit an empty fort tile, so apply its
                # fort damage even when there are no enemy units to receive
                # the volley.
                for _ in range(fort_hits):
                    queries.damage_fort(
                        target_prov, world_state.nation_data, world_state.map_data, context=context)
                continue

            fire_barrage(target_prov, guns, targets, world_state.nation_data)

            # Resolve the fort damage after this volley has been calculated so
            # the fort's current level protects against the shells that hit it.
            for _ in range(fort_hits):
                queries.damage_fort(
                    target_prov, world_state.nation_data, world_state.map_data, context=context)

    # Clear the casualties out before movement and combat run
    for province in world_state.map_data.values():
        if province.get("units"):
            province["units"] = [u for u in province["units"] if u.get("health", 0) > 0]

    # Guns stay put; the order has to be reissued next turn
    for unit in firing_units:
        unit["order"] = {"type": "MOVE", "path": []}

def process_pinning(context):
    """Resolve doomed ordinary charges before movement confirms incoming pins."""
    world_state = world_for(context)
    incoming_attacks = {}
    for unit, province in queries.ground_move_records(context):
        dest_id = unit["order"]["path"][0]
        dest_prov = world_state.id_to_province.get(dest_id)
        if dest_prov and queries.is_hostile_territory(
                queries.get_unit_combat_owner(unit), dest_prov.get("owner", "Unclaimed"),
                world_state.nation_data):
            incoming_attacks.setdefault(dest_id, []).append((unit, province["id"]))

    # --- NEW: RESOLVE SUICIDE CHARGES ---
    # If incoming attackers are so weak they'd die instantly, resolve the combat NOW
    # so they die, deal their damage, and don't pin the defenders.
    for dest_id, attackers_info in list(incoming_attacks.items()):
        dest_prov = world_state.id_to_province.get(dest_id)
        if not dest_prov: continue

        # Warships withdrawing to sea leave on the same step the charge enters.
        defenders = [unit for unit in dest_prov.get("units", [])
                     if not queries.warship_withdraws_to_sea(context, unit, dest_prov)]
        if not defenders: continue

        # Recognize the encounter before preparing aircraft, building a battle,
        # or projecting damage. Tactical combat, including a seemingly doomed
        # attack in either direction, must be fought on the battlefield.
        if tactical_campaign.tactical_encounter(context, {
                "units": [*defenders, *(unit for unit, _ in attackers_info)]}) is not None:
            continue

        tile_owner = dest_prov.get("owner", "Unclaimed")
        if tile_owner in c.UNPLAYABLE_NATIONS: continue

        friendly_defenders = [u for u in defenders if not queries.are_at_war(
            tile_owner, queries.get_unit_combat_owner(u), world_state.nation_data)]
        if not friendly_defenders: continue

        hostile_attackers = [
            info for info in attackers_info
            if queries.are_at_war(tile_owner, queries.get_unit_combat_owner(info[0]), world_state.nation_data)
        ]

        if not hostile_attackers: continue

        # "Not at war with the tile's owner" is not the same as "in this fight".
        # A third country sitting here on military access is at war with neither
        # side, and used to both add its attack to the defence and eat the
        # charge's damage. Keep only the defenders these attackers are actually
        # fighting.
        friendly_defenders = [
            u for u in friendly_defenders
            if any(queries.are_at_war(queries.get_unit_combat_owner(u),
                                      queries.get_unit_combat_owner(a), world_state.nation_data)
                   for a, _ in hostile_attackers)
        ]
        if not friendly_defenders: continue

        # A charge into a held tile is a head-on clash, so it is resolved by the
        # same rule as one: the garrison and the charge are the two sides, and
        # every lane crosses between them. Routing it through build_battle is
        # what stops the probe and the fight it is predicting from drifting
        # apart the moment either is tuned.
        attacker_units_only = [a_unit for a_unit, _ in hostile_attackers]
        queries.prepare_aircraft_for_ground_combat(friendly_defenders, world_state.nation_data,
                                                  attacker_units_only, context=context)
        probe = combat_rules.build_battle(
            [friendly_defenders, attacker_units_only], world_state.nation_data,
            terrain=dest_prov.get("terrain"), tiles=(dest_prov, dest_prov))

        # Use the same non-mutating damage projection the AI uses when it
        # decides whether this charge is worth issuing. The actual exchange is
        # still applied below, after the survival check, so the probe remains
        # simultaneous and side-effect free.
        incoming_on_charge = combat_rules.projected_incoming_damage(
            probe, world_state.nation_data)
        shots_at_defenders = []
        for lane in probe.lanes:
            for firing, receiving in ((lane.a, lane.b), (lane.b, lane.a)):
                # Per firing nation, not per side: exactly what exchange() does,
                # so the probe and the fight it predicts cannot disagree about
                # who a coalition member is actually shooting at.
                for member in firing.members:
                    if not member.targets:
                        continue
                    shot = combat_rules.volley(member.front, probe.shares,
                                               world_state.nation_data, province=dest_prov)
                    if receiving.side_index != CHARGE_SIDE:
                        shots_at_defenders.append((member.targets, shot, member.front))

        # A charge deeper than the lane can seat always has survivors, because
        # the surplus sits in reserve where nothing can reach it. Fifty militia
        # genuinely cannot all be shot down in one exchange, so the early
        # resolution below simply stops applying to charges that big.
        attackers_survive = any(
            probe.profiles.get(id(a_unit), a_unit).get("health", 1) > 0 and
            max(0, incoming_on_charge.get(id(a_unit), 0.0)
                - a_unit.get("defense", 0) * combat_rules.defense_multiplier(a_unit, world_state.nation_data))
            < a_unit.get("health", 1)
            for a_unit in attacker_units_only)

        if not attackers_survive:
            # 1. Attackers are obliterated. Apply their pitiful damage to the defenders.
            for targets, total_atk, sources in shots_at_defenders:
                apply_group_damage(
                    total_atk,
                    targets,
                    lambda unit, province=dest_prov: queries.get_fort_defense_bonus(
                        province, unit, world_state.nation_data, combat_active=True),
                    sources=[(unit, combat_rules.volley([unit], probe.shares, world_state.nation_data,
                                                         province=dest_prov))
                             for unit in sources], tile=dest_id,
                nation_data=world_state.nation_data)

            # 2. Kill the attackers and remove them from incoming_attacks
            for a_unit, a_origin_id in hostile_attackers:
                unit_events.record_damage(a_unit, max(0, a_unit.get("health", 0)),
                    [(unit, combat_rules.volley([unit], probe.shares, world_state.nation_data,
                                                province=dest_prov))
                     for lane in probe.lanes for side in (lane.a, lane.b)
                     for member in side.members if a_unit in member.targets for unit in member.front],
                    dest_id)
                a_unit["health"] = 0
                incoming_attacks[dest_id] = [info for info in incoming_attacks[dest_id] if info[0] != a_unit]

                # Cleanup dead units from their origin province immediately
                a_prov = world_state.id_to_province.get(a_origin_id)
                if a_prov:
                    a_prov["units"] = [u for u in a_prov["units"] if u.get("health", 0) > 0]

            # 3. Cleanup dead defenders in the destination province (just in case they died to scratch damage)
            dest_prov["units"] = [u for u in dest_prov["units"] if u.get("health", 0) > 0]

    # Movement keeps offensive routes until an incoming enemy actually arrives.
    # A surviving charge can still die or be stopped in a crossing before then.

def defer_tactical_meeting(context, prov1, prov2, units1, units2, *, mid_movement=False, pinned_units=None):
    """Hold tactical opponents at the destination; return other movers for ordinary crossing combat."""
    winner = tactical_campaign.tactical_meeting_side(
        context, prov1, prov2, units1, units2, pinned_units=pinned_units)
    if winner is None:
        return None
    sides = units1, units2
    destination = (prov1, prov2)[1 - winner]
    player = session_for(context).player_unit
    country = queries.get_unit_combat_owner(player)
    flag = "_skip_remaining_steps" if mid_movement else "_combat_locked"
    deferred = {id(player)}
    for opponent in sides[1 - winner]:
        if not queries.are_at_war(country, queries.get_unit_combat_owner(opponent), world_for(context).nation_data):
            continue
        opponent[flag] = True
        deferred.add(id(opponent))
        # Mid-step movers normally sit outside province lists. Put held defenders
        # back now so arrivals stop here and cannot capture the tile before combat.
        if not any(other is opponent for other in destination["units"]):
            destination["units"].append(opponent)
    return tuple([unit for unit in side if id(unit) not in deferred] for side in sides)


def resolve_meeting_engagement(prov1, prov2, units1, units2, nation_data):
    """Fights one meeting engagement: units1 (crossing into prov2) against
    units2 (crossing into prov1). Removes the dead from their provinces and
    combat-locks survivors only when both sides have survivors -- a one-sided
    result leaves the winners free to keep advancing this turn.

    The two sides are gathered by direction of travel, not by flag, so either
    of them can hold several nations at once and not all of them are in the
    fight. Who duels whom is combat_rules.build_battle's answer, the same one
    the tile fight uses, with the clash's two directions of travel as its two
    sides -- so a lane always crosses the divide, and a nation crossing
    alongside a belligerent without a war of its own is neither shot at nor
    stopped.

    Shared by the turn-start pass (combat_processor.process_meeting_engagements,
    using combat_rules.find_meeting_pairs) and the mid-movement pass
    (movement_processor.process_movement), since a swap is the same fight
    whichever step of the turn it happens on.

    Returns a MeetingResult. `survivors1`/`survivors2` are every living unit on
    each side, bystanders included -- the movement pass subtracts them from what
    it handed in to find the dead. `fought` is the id()s of the units that were
    actually in a firing line, which is what the callers gate "stop here" on.
    """
    unit_events.set_locations(prov1, units1)
    unit_events.set_locations(prov2, units2)
    result = resolve_meeting_volley(prov1, prov2, units1, units2, nation_data)

    # Only lock them in combat if the enemy survived -- and only the ones who
    # were fighting. A bystander crossing at the same moment walks on.
    fighters1 = [u for u in result.survivors1 if id(u) in result.fought]
    fighters2 = [u for u in result.survivors2 if id(u) in result.fought]

    if fighters2:
        for u in fighters1:
            u["_combat_locked"] = True
    if fighters1:
        for u in fighters2:
            u["_combat_locked"] = True

    prov1["units"] = [u for u in prov1["units"] if u.get("health", 0) > 0]
    prov2["units"] = [u for u in prov2["units"] if u.get("health", 0) > 0]

    return result


def resolve_meeting_volley(prov1, prov2, units1, units2, nation_data):
    """Apply a single simultaneous crossing volley to the supplied units."""
    sides = [units1, units2]
    grounded = {index for index, province in enumerate((prov1, prov2)) if not queries.is_water_province(province)}
    prepare_battle_aircraft(sides, nation_data, grounded, context=nation_data)
    # The narrower endpoint limits the fight, regardless of travel direction.
    battle = combat_rules.build_battle(
        sides, nation_data, width=combat_rules.meeting_combat_width(prov1, prov2), grounded_sides=grounded,
        # Each side is still in its own province, so that is where it fights.
        tiles=(prov1, prov2))

    # Front *and* reserve. `fought` is what stops a unit here, and a reserve that
    # walked on through the tile its own army is fighting over would be absurd --
    # it is in the battle, it just is not in the front rank of it.
    fought = {id(u)
              for lane in battle.lanes
              for side in (lane.a, lane.b)
              for u in side.front + side.reserve}

    # Unpack Convoys Caught in Land Engagements -- only those in the fight, and
    # only the ones actually standing on land. Each side is still in its own
    # province here, so that is the tile that decides it. The old test asked
    # whether *either* end of the swap was land, which unpacked a convoy at sea
    # whenever the enemy came from the shore: that is how three loaded divisions
    # became land units floating in the middle of province 620 in
    # saves/HOW DO YOU LAUNCH ARTILLERY FROM THE OCEAN, from where one of them
    # went on to shell Spain. process_combat has always read it this way.
    for side_units, side_prov in ((units1, prov1), (units2, prov2)):
        if queries.is_water_province(side_prov):
            continue
        for u in side_units:
            if id(u) in fought and u.get("type", "").startswith("Convoy"):
                queries.revert_transport(u, context=nation_data)

    apply_battle_volley(battle, nation_data, record_events=True)

    surviving_units1 = [u for u in units1 if u.get("health", 0) > 0]
    surviving_units2 = [u for u in units2 if u.get("health", 0) > 0]
    return MeetingResult(surviving_units1, surviving_units2, fought)


def process_meeting_engagements(context):
    """Resolve hostile crossings, or defer a tactical crossing to its destination tile."""
    world_state = world_for(context)
    # Which tiles swapped garrisons is decided by combat_rules, the same rule
    # the prediction bubbles are drawn from. The sides are read per pair, as we
    # get to them: a unit killed in one engagement must not still be counted in
    # the next engagement its province takes part in.
    for pair in combat_rules.find_meeting_pairs(world_state.map_data, world_state.nation_data):
        prov1, prov2, units1, units2 = combat_rules.meeting_sides(world_state.id_to_province, pair)
        pinned = queries.find_movement_pins(context)
        eligible = {id(unit) for unit, _province in queries.ground_move_records(context)} - pinned
        units1 = [unit for unit in units1 if id(unit) in eligible]
        units2 = [unit for unit in units2 if id(unit) in eligible]
        remaining = defer_tactical_meeting(context, prov1, prov2, units1, units2, pinned_units=pinned)
        if remaining is not None:
            units1, units2 = remaining
        if not units1 or not units2:
            continue
        resolve_meeting_engagement(prov1, prov2, units1, units2, world_state.nation_data)

def process_combat(context):
    """Fights everyone sharing a province, lane by lane.

    The tile splits into duels -- one per pair of hostile powers standing on it
    -- and terrain-adjusted combat-width front slots are divided among them.
    Each side of a lane fires the attack of its front rank, split across the
    *opposing front rank in that lane* and nothing else. Damage never crosses a
    lane boundary, so an ally fighting its own enemy beside you takes none of
    your fire and none of your enemy's.

    Units past a lane's allowance are in reserve: they deal no damage and take
    none. Depth stopped being a way to thin somebody else's volley -- the
    divisor is the front, not the stack -- and became a queue of replacements
    for the units in front of them. Bombardment is what reaches them.

    A nation on the tile with nobody to fight -- passing through on military
    access, or at war with somebody who is not standing here -- takes no part.
    Not just no damage: its convoys stay loaded, its orders survive, and its
    ships are not scuttled by other people's war.
    """
    world_state = world_for(context)
    for province in world_state.map_data.values():
        units = province.get("units", [])
        if len(units) < 2:
            continue

        is_land = not queries.is_water_province(province)
        unit_events.set_locations(province, units)

        # No automatic battle calculation precedes an eligible tactical fight.
        # Cancel only the routes of actual belligerents, preserving bystanders.
        if tactical_campaign.tactical_encounter(context, province) is not None:
            # Aircraft cannot join the tactical battlefield, and warships join only
            # naval battles. Keep their existing ground-exposure rules without
            # simulating the armies.
            queries.prepare_aircraft_for_ground_combat(
                units, world_state.nation_data, on_land=is_land, context=context)
            province["units"] = [unit for unit in units if unit.get("health", 0) > 0]
            units = province["units"]
            for unit in units:
                if queries.is_nation_in_combat_here(
                        queries.get_unit_combat_owner(unit), province, world_state.nation_data):
                    if is_land and unit.get("type", "").startswith("Convoy"):
                        queries.revert_transport(unit, context=context)
                    if is_land and queries.is_warship(unit.get("type", ""), context=context):
                        unit["health"] = 0
                    unit_actions.clear_move_path(unit)
            province["units"] = [unit for unit in units if unit.get("health", 0) > 0]
            continue

        queries.prepare_aircraft_for_ground_combat(units, world_state.nation_data, on_land=is_land, context=context)

        battle = combat_rules.build_battle(
            [units], world_state.nation_data, terrain=province.get("terrain"), tiles=(province,))
        fighters = set(battle.engaged)

        # Unpack Convoys Caught on Land -- only the ones in the battle.
        if is_land:
            for u in units:
                if queries.get_unit_combat_owner(u) in fighters and u.get("type", "").startswith("Convoy"):
                    queries.revert_transport(u, context=context)

        apply_battle_volley(battle, world_state.nation_data, province, record_events=True)

        # Remove dead units (HP <= 0) BEFORE checking if we should wipe paths
        surviving_units = [u for u in units if u.get("health", 0) > 0]
        province["units"] = surviving_units

        # Wipe queues and destroy misplaced naval units ONLY if combat is still ongoing
        if battle.lanes:
            # Pinned by its OWN enemies, not by anyone else's. The tile-wide test
            # that used to sit here froze a bystander in place because two other
            # countries were shooting at each other around it. Read after the
            # dead are cleared, so a side that wiped its enemy out is free again.
            still_fighting = {
                owner for owner in fighters
                if queries.is_nation_in_combat_here(owner, province, world_state.nation_data)
            }

            for u in surviving_units:
                if queries.get_unit_combat_owner(u) not in fighters:
                    continue

                if queries.get_unit_combat_owner(u) in still_fighting:
                    unit_actions.clear_move_path(u)

                # Immediately destroy warships caught in land combat
                if is_land and queries.is_warship(u.get("type", ""), context=context):
                    u["health"] = 0

            # Filter dead ships out
            province["units"] = [u for u in surviving_units if u.get("health", 0) > 0]

def check_for_post_combat_captures(context):
    """Assigns province ownership to units standing in an undefended enemy province."""
    world_state = world_for(context)
    for province in world_state.map_data.values():
        if queries.is_water_province(province):
            continue
        # Ownership and capture bounces wait for the tactical result too.
        if tactical_campaign.tactical_encounter(context, province) is not None:
            continue

        units = [unit for unit in province.get("units", []) if not queries.is_air_unit(unit, context=context)]
        if not units:
            continue

        current_owner = province.get("owner", "Unclaimed")
        turn_start_owner = province.get("_turn_start_owner", current_owner)

        # Get a list of unique owners of units currently in the tile
        unit_owners = list(set(queries.get_unit_combat_owner(u) for u in units))

        # If the original owner of the tile (from the start of the turn) is STILL HERE,
        # they automatically retain (or regain) ownership, regardless of HP.
        if turn_start_owner in unit_owners:
            if current_owner != turn_start_owner:
                ownership.conquer_province(context, province, turn_start_owner)
            continue

        # Ensure capturer is legally allowed to take the tile
        # You can't steal land from someone you are at peace with! A tile that
        # changed hands THIS TURN is judged against both the owner it started
        # the turn with and the owner it has now, so neither claim is lost to
        # order-of-execution in movement processing. Reading only the turn-start
        # owner -- which is what this used to do -- threw away the second half:
        # in saves/GERMAN TANK IN YUGOSLAVIA BUT NOT TAKEN, Yugoslavia retook
        # province 818 from Italy during movement, so the German tank that then
        # killed the garrison was judged against Italy, an ally, and could not
        # take a tile it had just cleared of every defender.
        claim_owners = {current_owner, turn_start_owner}
        valid_capturer_units = [
            u for u in units
            if any(o in c.OWNERLESS_OWNERS
                   or queries.are_at_war(queries.get_unit_combat_owner(u), o, world_state.nation_data)
                   for o in claim_owners)
        ]

        if not valid_capturer_units:
            continue # No one here is legally allowed to capture the tile

        # Use the same health/attack/speed ranking that combat bubbles use.
        top_nations = queries.rank_combat_nations_by_health(valid_capturer_units)

        capturer = None

        # If one clear winner, they take it
        if len(top_nations) == 1:
            capturer = top_nations[0]
        # If there's a tie, run through the tiebreaker cascade
        elif len(top_nations) > 1:
            # Tiebreaker 3: Let fate decide, or bounce.
            if queries.get_scenario_flag("bounce_tiebreaker", c.DEFAULT_BOUNCE_TIEBREAKER, world_state.scenario_settings):
                capturer = None

                # Bounce all valid capturer units back to where they came from
                for u in valid_capturer_units:
                    if "_previous_province_id" in u:
                        prev_prov_id = u.pop("_previous_province_id")
                        prev_prov = world_state.id_to_province.get(prev_prov_id)
                        if prev_prov:
                            if u in units:
                                units.remove(u)
                                province["units"].remove(u)
                            u["_current_province_id"] = prev_prov_id
                            if u not in prev_prov.get("units", []):
                                prev_prov.setdefault("units", []).append(u)
                            unit_actions.clear_move_path(u)
            else:
                capturer = random.choice(top_nations)

        # Finalize Capture Logic
        if capturer:
            if capturer != current_owner:
                # faction core transfer stuff
                true_owner = queries.get_faction_core_transfer_target(capturer, province, world_state.nation_data)
                ownership.conquer_province(context, province, true_owner)

            # Scuttle ships if an enemy takes the tile they are on
            is_land = not queries.is_water_province(province)
            if is_land:
                for u in units:
                    if queries.is_warship(u.get("type", ""), context=context):
                        # Use capturer instead of true_owner here so ships are correctly scuttled even if core transferred
                        if queries.is_hostile_territory(capturer, u["owner"], world_state.nation_data):
                            u["health"] = 0
                province["units"] = [u for u in province["units"] if u.get("health", 0) > 0]
        else:
            # If no capturer (e.g., bounce tiebreaker triggered), revert any order-of-execution captures
            if current_owner != turn_start_owner:
                ownership.conquer_province(context, province, turn_start_owner)
