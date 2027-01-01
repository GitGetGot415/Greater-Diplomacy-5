"""Diplomatic state that changes with time: truces, modifiers, claims, wartime access, and conflicting support."""

from data.state_access import world_for, session_for
from map_logic.ai import ai_prompts
from data import queries
from map_logic.diplomacy.diplomacy_events import log_global_event
from map_logic.diplomacy import global_rules, military_attaches, restrictions, volunteers, war_actions
from map_logic.diplomacy.diplomacy_messages import send_message, send_game_notice, RELEASE_FAILED_ACTION, RELEASE_LOST_TERRITORY_ACTION
from map_logic.territory import ownership
from map_logic.diplomacy.puppet_actions import apply_puppet_release, plan_puppet_release


def decay_modifiers_and_truces(context):
    """Ages down temporary relation modifiers, truces, and war-duration counters."""
    world_state = world_for(context)
    for country_name, data in list(world_state.nation_data.items()):
        if not isinstance(data, dict):
            continue

        temp_mods = data.get("temp_modifiers", {})
        for target, mods in temp_mods.items():
            for mod_name in list(mods.keys()):
                entry = mods[mod_name]
                value = queries.modifier_value(entry)
                decay = queries.modifier_decay(entry)
                turns = queries.modifier_turns(entry)

                # Fade toward zero by `decay` a turn. A decay of 0 is a grudge
                # that does not soften on its own -- it ends when its `turns`
                # run out, or never.
                if value > 0:
                    value = max(0, value - decay)
                elif value < 0:
                    value = min(0, value + decay)

                if turns is not None:
                    turns -= 1

                if value == 0 or (turns is not None and turns <= 0):
                    del mods[mod_name]
                elif isinstance(entry, dict):
                    entry["value"] = value
                    entry["turns"] = turns
                else:
                    mods[mod_name] = value

        # --- AGE TREATY RESTRICTIONS (demilitarization) ---
        restrictions.tick(data)

        # --- DECAY TRUCES ---
        truces = data.get("truces", {})
        for target in list(truces.keys()):
            if truces[target] > 0:
                truces[target] -= 1
            if truces[target] <= 0:
                del truces[target]

        # --- INCREMENT WAR DURATIONS ---
        war_durs = data.setdefault("war_durations", {})

        # 1. Safely increment durations for all currently active wars
        for enemy in data.get("at_war_with", []):
            war_durs[enemy] = war_durs.get(enemy, 0) + 1

        # 2. Clean up stale tracking data for ended wars
        for enemy in list(war_durs.keys()):
            if enemy not in data.get("at_war_with", []):
                del war_durs[enemy]


def process_claim_queues(context):
    """Ticks down every country's claim/revoke/return/puppet-release queues by
    one turn, applying whichever entries finish this turn."""
    world_state = world_for(context)
    session_state = session_for(context)
    for country_name, data in list(world_state.nation_data.items()):
        if not isinstance(data, dict):
            continue

        claim_queue = data.get("claim_queue", [])
        if claim_queue:
            current_claim = claim_queue[0]
            current_claim["turns_left"] -= 1

            if current_claim["turns_left"] <= 0:
                prov_id = current_claim["prov_id"]
                data.setdefault("claims", []).append(prov_id)
                claim_queue.pop(0)

                if country_name == session_state.player_country:
                    context.show_feedback(f"Claim on province {prov_id} complete.")

        # --- PROCESS REVOKE QUEUE (Simultaneous) ---
        revoke_queue = data.get("revoke_queue", [])
        if revoke_queue:
            # Iterate backwards so we can safely pop elements as they complete
            for i in range(len(revoke_queue) - 1, -1, -1):
                rq = revoke_queue[i]
                rq["turns_left"] -= 1

                if rq["turns_left"] <= 0:
                    prov_id = rq["prov_id"]
                    claims = data.get("claims", [])
                    if prov_id in claims:
                        claims.remove(prov_id)

                    # --- NEW: Strip the core from the province map data! ---
                    prov = world_state.id_to_province.get(prov_id)
                    if prov and country_name in prov.get("cores", []):
                        prov["cores"].remove(country_name)

                    revoke_queue.pop(i)

                    if country_name == session_state.player_country:
                        context.show_feedback(f"Claim on province {prov_id} revoked.")
        # --- PROCESS RETURN QUEUE (Simultaneous) ---
        return_queue = data.get("return_queue", [])
        if return_queue:
            for i in range(len(return_queue) - 1, -1, -1):
                rq = return_queue[i]
                rq["turns_left"] -= 1

                if rq["turns_left"] <= 0:
                    prov_id = rq["prov_id"]
                    recipient = rq["recipient"]

                    prov = world_state.id_to_province.get(prov_id)
                    if prov and prov.get("owner") == country_name:
                        # Return the province to the intended recipient!
                        ownership.conquer_province(context, prov, recipient)

                        if country_name == session_state.player_country:
                            context.show_feedback(f"Returned province {prov_id} to {queries.get_country_display_name(recipient, world_state.nation_data)}.")

                    return_queue.pop(i)

        # --- PROCESS PUPPET RELEASE QUEUE ---
        release_queue = data.get("release_puppet_queue", [])
        if release_queue:
            ready_to_release = []
            for i in range(len(release_queue) - 1, -1, -1):
                release_queue[i]["turns_left"] -= 1
                if release_queue[i]["turns_left"] <= 0:
                    ready_to_release.insert(0, release_queue.pop(i))

            for rq in ready_to_release:
                core_country = rq["core_nation"]
                release_type = rq["release_type"]
                plan = plan_puppet_release(world_state.map_data, world_state.nation_data, country_name, core_country,
                                           release_type, rq.get("keep_cores", False), destination=rq.get("destination"))
                if plan.action:
                    country = apply_puppet_release(world_state.map_data, world_state.nation_data,
                                                   country_name, core_country, context, release_type, plan)
                    name = queries.get_country_display_name(country, world_state.nation_data)
                    session_state.releases_this_turn[country, country_name] = name
                    if country_name == session_state.player_country:
                        count = len(plan.provinces)
                        context.show_feedback(f"Transferred {count} {'province' if count == 1 else 'provinces'} to {name}.")
                else:
                    core_name = queries.get_country_display_name(core_country, world_state.nation_data, use_library=True)
                    text = ai_prompts.AI_FALLBACK_RESPONSES["RELEASE_FAILED"].format(country=core_name, reason=plan.reason)
                    send_game_notice(context, country_name, text, action=RELEASE_FAILED_ACTION)


def report_release_territory_losses(context):
    """Tell the ordering country when its release ends the turn without land."""
    session_state = session_for(context)
    releases = session_state.releases_this_turn
    if not releases:
        return
    session_state.releases_this_turn = {}
    world = world_for(context)
    living = queries.get_living_countries(world.map_data)
    for (country, receiver), name in releases.items():
        if country in living:
            continue
        content = ai_prompts.AI_FALLBACK_RESPONSES["RELEASE_LOST_TERRITORY"].format(country=name)
        send_game_notice(context, receiver, content, action=RELEASE_LOST_TERRITORY_ACTION)


def end_conflicting_support(context):
    """Apply the attaché revocations and volunteer returns that AI hosts scheduled on the previous turn."""
    nation_data = world_for(context).nation_data
    for ended, event, text_key, action in (
            (military_attaches.process_scheduled_revocations(nation_data),
             "{host} has revoked {sender}'s military attaché", "ATTACHE_REVOKED", military_attaches.REVOKE_ACTION),
            (volunteers.process_scheduled_send_homes(context),
             "{host} has sent {sender}'s volunteer divisions home", "VOLUNTEERS_SENT_HOME", volunteers.SEND_HOME_ACTION)):
        for sender, host in ended:
            reason = military_attaches.allied_conflict_reason(sender, host, nation_data)
            cause = "because their sides are at war" if reason else "for supporting its enemy"
            text = ai_prompts.AI_FALLBACK_RESPONSES[f"{'ALLIED_CONFLICT' if reason else 'ENEMY_SUPPORT'}_{text_key}"]
            log_global_event(nation_data, f"{event.format(host=host, sender=sender)} {cause}.")
            send_message(context, host, sender, text.format(reason=reason), "DIPLOMACY", extra={"action": action})


def reconcile_ai_wartime_access(context):
    """Review automatic grants against the wars and alliances that now exist."""
    nation_data = world_for(context).nation_data
    for grantor, data in nation_data.items():
        if not global_rules.is_ai_controlled(context, grantor):
            continue
        reasons = data.get("military_access_reasons")
        if not isinstance(reasons, dict):
            continue
        for grantee, source in list(reasons.items()):
            if source != "war":
                continue
            _, reason = war_actions.shared_war_access(grantee, grantor, nation_data)
            if reason and war_actions.revoke_military_access(nation_data, grantor, grantee):
                log_global_event(nation_data, f"{grantor} revoked {grantee}'s military access.")
                send_message(context, grantor, grantee, ai_prompts.AI_FALLBACK_RESPONSES[reason],
                             "DIPLOMACY", extra={"action": "REVOKE_MILITARY_ACCESS"})


def schedule_conflicting_support_ends(context):
    """Record new AI attaché and volunteer conflicts for processing on the next turn."""
    nation_data, session = world_for(context).nation_data, session_for(context)
    human_hosts = {*session.active_players, session.player_country}
    military_attaches.schedule_conflict_revocations_for_ai_hosts(nation_data, human_hosts)
    volunteers.schedule_conflict_send_homes_for_ai_hosts(nation_data, human_hosts)
