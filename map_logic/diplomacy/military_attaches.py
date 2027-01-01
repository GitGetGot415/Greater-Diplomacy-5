"""Military attachés: temporary, host-approved intelligence sharing."""

from data import queries
from map_logic.ai import ai_prompts


ACTION = "SEND_MILITARY_ATTACHE"
WITHDRAW_ACTION = "WITHDRAW_MILITARY_ATTACHE"
REVOKE_ACTION = "REVOKE_MILITARY_ATTACHE"
PENDING_REVOKE_KEY = "pending_military_attache_revocations"


def shared_view(country, nation_data, hosts=()):
    """Countries whose view ``country`` shares: its friendly countries, and those of each attaché host in ``hosts``."""
    view = queries.get_all_friendly_nations(country, nation_data)
    for host in hosts:
        view.update(queries.get_all_friendly_nations(host, nation_data))
    return view


def is_eligible(sender, host, nation_data):
    """Whether ``sender`` may have an attaché at the at-war ``host``."""
    if sender == host:
        return False, "A country cannot send a military attaché to itself."
    if sender not in nation_data or host not in nation_data:
        return False, "That country no longer exists."
    if not queries.get_enemies(host, nation_data):
        return False, "Military attachés can only be sent to countries at war."
    if queries.are_at_war(sender, host, nation_data):
        return False, "You cannot send a military attaché to an enemy."
    if shared_view(host, nation_data) <= shared_view(sender, nation_data):
        return False, "You already see everything that country sees."
    return True, ""


def hosts_for(sender, nation_data):
    """Active attaché hosts for ``sender``; malformed old state is ignored."""
    hosts = nation_data.get(sender, {}).get("military_attaches", [])
    if not isinstance(hosts, list):
        return []
    return list(dict.fromkeys(host for host in hosts
                              if is_eligible(sender, host, nation_data)[0]))


def can_send(sender, host, nation_data, requested=()):
    """Whether ``sender`` may send a new attaché to ``host``.

    An attaché shows the view of its host's whole side, so a second one on that
    side adds nothing. One that is already there stays if its host joins the
    side of another host later. ``requested`` names hosts that count as covered
    although they have not answered yet.
    """
    legal, reason = is_eligible(sender, host, nation_data)
    if not legal:
        return False, reason
    hosts = hosts_for(sender, nation_data)
    if host in hosts:
        return False, "You already have a military attaché there."
    if shared_view(host, nation_data) <= shared_view(sender, nation_data, (*hosts, *requested)):
        return False, "Your other military attachés already show you everything that country sees."
    return True, ""


def attaches_from(host, nation_data):
    """Countries currently seeing through a military attaché at ``host``."""
    return [sender for sender in nation_data if host in hosts_for(sender, nation_data)]


def supports_an_enemy(sender, host, nation_data):
    """Whether ``sender`` is aiding a country currently fighting ``host``.

    An attaché is an intelligence privilege, not a way to observe both sides of
    the same war. A volunteer offer still awaiting its host's answer is private
    diplomacy, not active support; only divisions already travelling or
    deployed reveal a conflicting commitment.
    """
    enemies = set(queries.get_enemies(host, nation_data))
    if not enemies:
        return False

    sender_data = nation_data.get(sender, {})
    missions = sender_data.get("volunteer_missions", {})
    if isinstance(missions, dict):
        for enemy in enemies:
            mission = missions.get(enemy)
            if isinstance(mission, dict) and mission.get("state") in ("OUTBOUND", "DEPLOYED"):
                return True

    observed_hosts = hosts_for(sender, nation_data)
    return any(enemy in observed_hosts for enemy in enemies)


def allied_conflict_reason(sender, host, nation_data):
    """Why a war between the sender's side and the host's side rules out support, or an empty string."""
    host_enemies, sender_enemies = queries.allied_war_conflicts(sender, host, nation_data)
    if any(queries.are_in_same_faction(sender, enemy, nation_data) for enemy in host_enemies):
        key = "ALLIED_CONFLICT_FACTION"
    elif host_enemies:
        key = "ALLIED_CONFLICT_SUBJECT"
    elif sender_enemies:
        key = "ALLIED_CONFLICT_HOST_SIDE"
    else:
        return ""
    return ai_prompts.AI_FALLBACK_RESPONSES[key]


def conflict_reason(sender, host, nation_data):
    """Why an AI ``host`` refuses or ends an attaché or volunteers from ``sender``, or an empty string."""
    reason = allied_conflict_reason(sender, host, nation_data)
    if not reason and supports_an_enemy(sender, host, nation_data):
        reason = ai_prompts.AI_FALLBACK_RESPONSES["ENEMY_SUPPORT"]
    return reason


def ai_can_accept(sender, host, nation_data, eligibility=can_send):
    """AI-only acceptance rule for an attaché request, or for volunteers with their own ``eligibility``."""
    legal, reason = eligibility(sender, host, nation_data)
    if legal:
        reason = conflict_reason(sender, host, nation_data)
    return not reason, reason


def send(sender, host, nation_data):
    """Record an accepted attaché request, returning ``(changed, reason)``."""
    legal, reason = can_send(sender, host, nation_data)
    if legal:
        queries.add_nation_list_entry(nation_data, sender, "military_attaches", host)
    return legal, reason


def withdraw(sender, host, nation_data):
    """Recall an attaché, returning whether there was one to recall."""
    return queries.remove_nation_list_entry(nation_data, sender, "military_attaches", host)


def revoke_by_host(host, sender, nation_data):
    """Remove ``sender``'s attaché from ``host`` at the host's discretion."""
    return withdraw(sender, host, nation_data)


def schedule_conflict_ends(nation_data, pending_key, supports, human_hosts=()):
    """Schedule the end of each (sender, host) support that an AI host does not accept any more.

    Every host makes this decision against the same snapshot. This matters when
    a sender supports both sides of one war: each side learns about the other
    support at the same moment, so both grant it first and both subsequently
    schedule its end. The end itself is deliberately deferred to the following
    turn: no country can react to support before it has learned the request was
    accepted. Attachés and volunteers share this rule.
    """
    conflicts = [(sender, host) for sender, host in supports
                 if host not in human_hosts and conflict_reason(sender, host, nation_data)]
    scheduled = []
    for sender, host in conflicts:
        host_data = nation_data.get(host, {})
        pending = host_data.setdefault(pending_key, [])
        if not isinstance(pending, list):
            pending = host_data[pending_key] = []
        if sender not in pending:
            pending.append(sender)
            scheduled.append((sender, host))
    return scheduled


def process_scheduled_ends(nation_data, pending_key, end):
    """Call end(host, sender) for each end scheduled last turn. Return the (sender, host) pairs that ended."""
    ended = []
    for host, host_data in nation_data.items():
        pending = host_data.pop(pending_key, []) if isinstance(host_data, dict) else None
        if isinstance(pending, list):
            ended.extend((sender, host) for sender in dict.fromkeys(pending) if end(host, sender))
    return ended


def schedule_conflict_revocations_for_ai_hosts(nation_data, human_hosts=()):
    """Schedule revocation by AI hosts whose observers support an enemy or are on its side."""
    supports = [(sender, host) for sender in nation_data for host in hosts_for(sender, nation_data)]
    return schedule_conflict_ends(nation_data, PENDING_REVOKE_KEY, supports, human_hosts)


def process_scheduled_revocations(nation_data):
    """Carry out AI attaché revocations that were scheduled last turn."""
    return process_scheduled_ends(nation_data, PENDING_REVOKE_KEY,
                                  lambda host, sender: revoke_by_host(host, sender, nation_data))


def reconcile(nation_data):
    """Immediately withdraw attachés whose host is no longer eligible."""
    withdrawn = []
    for sender, data in list(nation_data.items()):
        if not isinstance(data, dict):
            continue
        hosts = data.get("military_attaches", [])
        if not isinstance(hosts, list):
            data.pop("military_attaches", None)
            continue
        kept = []
        for host in hosts:
            if is_eligible(sender, host, nation_data)[0]:
                kept.append(host)
            else:
                withdrawn.append((sender, host))
        if kept:
            data["military_attaches"] = list(dict.fromkeys(kept))
        else:
            data.pop("military_attaches", None)
    return withdrawn
