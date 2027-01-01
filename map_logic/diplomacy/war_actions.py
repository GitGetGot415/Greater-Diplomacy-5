"""War state mutations: declaring, joining, and ending wars, plus the shared
military-access helper the puppet/faction paths also reach for.

Works alongside puppet_actions.py and faction_actions.py. These modules import
each other where the concerns interact.
"""

# Faction, subject, and deal mutations call war actions. Keep their imports local to avoid cycles.

from data import queries
from data.world_nations import WorldNations
from map_logic.diplomacy.diplomacy_events import log_global_event
from map_logic.diplomacy.diplomacy_messages import clear_pending
import data.constants as c

from map_logic.diplomacy import guarantees, military_attaches


# --- SHARED STATE EDITS ---
# The small, repeated edits to a country's diplomatic bookkeeping. Each was
# written out three or four times below with a different guard style, and the
# odd one out was the one that could raise.

def revoke_military_access(nation_data, grantor, grantee):
    """Remove one grant and its automatic renewal reason."""
    data = nation_data.get(grantor, {})
    if not isinstance(data, dict):
        return False
    access = data.get("military_access")
    removed = isinstance(access, list) and grantee in access
    if removed:
        access[:] = [country for country in access if country != grantee]
        if isinstance(nation_data, WorldNations):
            nation_data.world.diplomacy_revision += 1
    reasons = data.get("military_access_reasons")
    if isinstance(reasons, dict):
        reasons.pop(grantee, None)
    return removed


def sever_military_access(nation_data, a, b):
    """Drop passage and outstanding requests in both directions."""
    for grantor, grantee in ((a, b), (b, a)):
        revoke_military_access(nation_data, grantor, grantee)
        clear_pending(nation_data, grantee, grantor, only_actions=["REQ_MILITARY_ACCESS"])


def shared_war_access(grantee, grantor, nation_data):
    """Common enemies that justify AI passage, and the refusal reason if none."""
    if any(queries.allied_war_conflicts(grantee, grantor, nation_data)):
        return set(), "ACCESS_ALLIED_CONFLICT"
    mutual = set(queries.get_enemies(grantee, nation_data)).intersection(queries.get_enemies(grantor, nation_data))
    return mutual, "" if mutual else "ACCESS_NO_SHARED_ENEMY"


def reconcile_retired_military_access(nation_data, active_countries):
    """Remove grants involving defunct countries and preserve faction exiles."""
    for country, data in nation_data.items():
        if not isinstance(data, dict):
            continue
        targets = set()
        for field, container in (("military_access", list), ("military_access_reasons", dict)):
            entries = data.get(field)
            if isinstance(entries, container):
                targets.update(target for target in entries if isinstance(target, str))
        for target in targets:
            if country not in active_countries or target not in active_countries:
                sever_military_access(nation_data, country, target)


def add_enemy(nation_data, country, other):
    """Puts `other` on `country`'s war list. True when it wasn't already there."""
    enemies = nation_data.setdefault(country, {}).setdefault("at_war_with", [])
    if other in enemies:
        return False
    enemies.append(other)
    if isinstance(nation_data, WorldNations):
        nation_data.world.diplomacy_revision += 1
    return True


def remove_enemy(nation_data, country, other):
    """Takes `other` off `country`'s war list. True when it was on it.

    The mirror of add_enemy, and written out in two different styles by the
    peace paths -- one indexing nation_data directly, one going through .get().
    """
    enemies = nation_data.get(country, {}).get("at_war_with")
    if not enemies or other not in enemies:
        return False
    enemies.remove(other)
    if isinstance(nation_data, WorldNations):
        nation_data.world.diplomacy_revision += 1
    return True


def link_war(nation_data, a, b):
    """Puts two countries on each other's war list and revokes their passage.

    Four call sites wrote this out; one of them indexed nation_data directly
    and raised KeyError for a country that had never been given the key.  This
    is also used for faction calls to arms and puppet cascades, so it is the
    one place every route into a war must remove bilateral military access.
    """
    sever_military_access(nation_data, a, b)
    for country, other in ((a, b), (b, a)):
        if add_enemy(nation_data, country, other):
            nation_data[country].setdefault("war_durations", {})[other] = 0


def reconcile_military_access(nation_data):
    """Remove access grants that contradict a currently recorded war.

    Older saves and editor/script mutations can write ``at_war_with`` directly
    instead of using :func:`link_war` or :func:`finalize_war`.  Reconcile the
    whole state on load and at the end of a diplomacy turn so neither a stale
    one-sided war list nor a legacy save can show an impossible access grant.
    """
    enemy_pairs = set()
    for country, data in nation_data.items():
        if not isinstance(country, str) or not isinstance(data, dict):
            continue
        enemies = data.get("at_war_with", [])
        if not isinstance(enemies, list):
            continue
        for enemy in enemies:
            if (isinstance(enemy, str) and enemy != country
                    and enemy in nation_data):
                enemy_pairs.add(tuple(sorted((country, enemy))))

    for a, b in enemy_pairs:
        sever_military_access(nation_data, a, b)


def clear_war_call_cooldowns(nation_data, country, other):
    """Lets `country` ask `other` for help again immediately.

    Both a new war and a newly joined war reset these, so an ally who was
    turned down last turn can be asked again now the situation has changed.
    Deliberately one-directional: a new war clears only the belligerent's own
    cooldowns, while joining a war clears both sides'.
    """
    cooldowns = nation_data.get(country, {}).get("diplo_cooldowns", {}).get(other)
    if cooldowns:
        cooldowns.pop("CALL_TO_ARMS", None)
        cooldowns.pop("JOIN_WARS", None)


def _break_for_independence(map_data, nation_data, rebel, master, headline):
    """Cuts a puppet loose because the two of them went to war.

    Written out twice, once per direction, differing only in the headline: a
    puppet that attacks its master is rebelling, one that is attacked has
    independence forced on it. Either way the master keeps a claim on every
    province the rebel holds, which is what gives the war a wargoal.
    """
    # Local import: avoids a circular import with map_logic.diplomacy.puppet_actions.
    from map_logic.diplomacy.puppet_actions import break_puppet_link
    break_puppet_link(nation_data, master, rebel, map_data=map_data)

    master_claims = nation_data.setdefault(master, {}).setdefault("claims", [])
    for prov in map_data.values():
        if prov.get("owner") == rebel and prov["id"] not in master_claims:
            master_claims.append(prov["id"])

    log_global_event(nation_data, headline)


def save_own_pre_war_map(map_data, nation_data, country):
    """Snapshots one country's borders as it enters a war, if it is not already
    in one.

    The faction version of this has existed all along, and until peace started
    handing occupied land back it was enough: the snapshot only ever fed the
    Faction Territories map and the faction-core capture rule, both of which are
    about factions by definition. A country with no faction had no record of where
    its borders were before the shooting started, so deal_effects had nothing to
    restore them to and war_score fell back to reading the first core on the
    tile -- which is a decent guess and wrong for any land held long enough to
    stop being anybody's core.

    Written once, at the start of the first war, and left alone until the last
    one ends: taking a fresh snapshot per war would quietly ratify every
    conquest made in the previous one.

    A defeated puppet has no wars and no land. It keeps the record of the war
    that its master is still fighting.
    """
    if queries.get_enemies(country, nation_data):
        return
    borders = {str(prov["id"]): country for prov in map_data.values() if prov.get("owner") == country}
    if borders:
        nation_data.setdefault("WAR_PRE_MAPS", {})[country] = borders


def clear_own_pre_war_map_if_peace(nation_data, country):
    """Drops the snapshots of this country and its puppets once they have no wars left to measure against."""
    if queries.get_enemies(country, nation_data):
        return
    maps = nation_data.get("WAR_PRE_MAPS")
    if isinstance(maps, dict):
        for member in (country, *queries.iter_puppet_descendants(country, nation_data)):
            if not queries.get_enemies(member, nation_data):
                maps.pop(member, None)


def finalize_war(map_data, nation_data, a, b, activate_guarantees=True):
    # Local import: avoids a circular import with map_logic.diplomacy.faction_actions.
    from map_logic.diplomacy.faction_actions import finalize_faction_leave, leave_faction
    # Local import: avoids a circular import with map_logic.diplomacy.puppet_actions.
    from map_logic.diplomacy.puppet_actions import pull_puppets_into_war, pull_master_into_war

    master_a = nation_data.get(a, {}).get("master", "")
    master_b = nation_data.get(b, {}).get("master", "")

    # A faction cannot contain belligerents. Usually the declarer leaves before
    # the war begins. A master/puppet war is different: the puppet is about to
    # become independent, so it must leave instead. finalize_faction_leave
    # correctly refuses to move an ordinary puppet on its own, but that rule
    # used to leave the newly independent puppet in its former master's faction
    # after this branch broke the puppet link below (Italy/Albania was the
    # visible case). leave_faction is the shared, ungated mutation used by that
    # forced independence transition.
    if queries.are_in_same_faction(a, b, nation_data):
        if master_a == b:
            leave_faction(nation_data, a)
        elif master_b == a:
            leave_faction(nation_data, b)
        else:
            finalize_faction_leave(nation_data, a)

    # If they are master and puppet, break the bond and declare independence
    if master_a == b:
        _break_for_independence(map_data, nation_data, rebel=a, master=b,
                                headline=f"{a} has declared a war of independence against {b}!")
    elif master_b == a:
        _break_for_independence(map_data, nation_data, rebel=b, master=a,
                                headline=f"{b} has achieved independence after being attacked by {a}!")

    fac_a = queries.get_country_faction(a, nation_data)
    fac_b = queries.get_country_faction(b, nation_data)

    if fac_a and not queries.is_faction_at_war(fac_a, nation_data):
        queries.save_faction_pre_war_map(fac_a, map_data, nation_data)
    if fac_b and not queries.is_faction_at_war(fac_b, nation_data):
        queries.save_faction_pre_war_map(fac_b, map_data, nation_data)

    for country in (a, b):
        if not queries.get_country_faction(country, nation_data):
            save_own_pre_war_map(map_data, nation_data, country)

    # Going to war ends passage between the two, both the standing grant and any
    # request still in flight. This used to inline the grant half only, so a
    # REQ_MILITARY_ACCESS pending when war was declared survived it and could
    # still be answered mid-war; the puppet and faction paths, which go through
    # sever_military_access, always cleared both.
    sever_military_access(nation_data, a, b)

    # The ordinary declaration UI refuses to break a truce, but a defensive
    # guarantee can legitimately bring a guarantor into an existing war. Once
    # that happens the old bilateral truce cannot remain as a stale exemption.
    for country, other in ((a, b), (b, a)):
        nation_data.get(country, {}).get("truces", {}).pop(other, None)

    for country, other in [(a, b), (b, a)]:
        if add_enemy(nation_data, country, other):
            # NEW: Track war duration for the minimum war length before the AI makes peace
            nation_data[country].setdefault("war_durations", {})[other] = 0

        # Clear faction war cooldowns so allies can be called in
        faction = queries.get_country_faction(country, nation_data)
        if faction:
            for member in queries.get_faction_members(faction, nation_data):
                clear_war_call_cooldowns(nation_data, country, member)

    # Pull subjects into the fray
    pull_puppets_into_war(a, b, map_data, nation_data)
    pull_puppets_into_war(b, a, map_data, nation_data)

    # Pull masters into the fray (which cascades to their other puppets)
    pull_master_into_war(a, b, map_data, nation_data)
    pull_master_into_war(b, a, map_data, nation_data)

    if activate_guarantees:
        # A promise only defends its target. `a` initiated this war, so
        # guarantees held over `b` pull their guarantors in against `a`;
        # guarantees over `a` do nothing. Use the same finalizer for that war
        # so access, truce, faction, puppet and duration bookkeeping agree.
        # These are defensive entries, not fresh declarations, so the nested
        # call deliberately does not wake up guarantees protecting `a`.
        for guarantor in guarantees.defensive_guarantors(b, a, nation_data):
            finalize_war(map_data, nation_data, guarantor, a,
                         activate_guarantees=False)
            log_global_event(nation_data,
                             f"{guarantor} has honoured its guarantee of {b} against {a}.")

    guarantees.reconcile(nation_data)
    military_attaches.reconcile(nation_data)

def finalize_neutral(nation_data, a, b):
    # Local import: avoids a circular import with map_logic.diplomacy.puppet_actions.
    from map_logic.diplomacy.puppet_actions import pull_puppets_into_peace

    for country, other in [(a, b), (b, a)]:
        remove_enemy(nation_data, country, other)

        # Apply Temporary Post-War Modifier
        queries.add_temporary_modifier(country, other, "recent_war", c.REL_MOD_RECENT_WAR, nation_data)

        # Apply Non-Aggression Pact. A zero-turn setting means there is no
        # truce to record at all, rather than a stale zero-valued entry.
        truces = nation_data[country].setdefault("truces", {})
        if queries.world_truce_turns(nation_data) > 0:
            truces[other] = queries.world_truce_turns(nation_data)
        else:
            truces.pop(other, None)

    # Subdue puppets
    pull_puppets_into_peace(a, b, nation_data)
    pull_puppets_into_peace(b, a, nation_data)

    fac_a = queries.get_country_faction(a, nation_data)
    fac_b = queries.get_country_faction(b, nation_data)

    if fac_a: queries.clear_faction_pre_war_map_if_peace(fac_a, nation_data)
    if fac_b: queries.clear_faction_pre_war_map_if_peace(fac_b, nation_data)

    clear_own_pre_war_map_if_peace(nation_data, a)
    clear_own_pre_war_map_if_peace(nation_data, b)
    military_attaches.reconcile(nation_data)
