from data.state_access import world_for, session_for
import data.queries as queries
from map_logic.actions import production_actions, unit_actions
from map_logic.ai import ai_construction, ai_movement, ai_research, ai_world
from map_logic.system32 import research_processor

# --- AUTOMATE THIS TURN ---

def automate_player_construction(context):
    with ai_world.shared_snapshot(context):
        ai_construction.process_ai_economy_decisions(context, countries=[session_for(context).player_country])

def automate_player_movement(context):
    with ai_world.shared_snapshot(context):
        ai_movement.process_ai_unit_orders(context, countries=[session_for(context).player_country])

def automate_player_research(context):
    ai_research.process_ai_research(context, countries=[session_for(context).player_country])


def run_enabled_automation(context, automation):
    """Prepare the current player's next turn in the usual pass order."""
    if automation.get("construction"):
        automate_player_construction(context)
    if automation.get("movement"):
        automate_player_movement(context)
    if automation.get("research"):
        automate_player_research(context)


# --- CLEAR ---

def clear_player_construction(context):
    """Cancel construction and recruitment through the production refund rule."""
    player = session_for(context).player_country
    for province in world_for(context).map_data.values():
        if not production_actions.production_permission(context, player, province):
            continue
        for queue in ("building_queue", "unit_queue"):
            while province.get(queue):
                production_actions.cancel_production(context, player, province, queue, len(province[queue]) - 1)


def clear_player_movement(context):
    """Stop commanded marches and flights to a new base, and return whether any route changed."""
    player = session_for(context).player_country
    changed = False
    for province in world_for(context).map_data.values():
        for unit in queries.units_with_carrier_aircraft(province.get("units", [])):
            order = unit.get("order") or {}
            if ((order.get("type") == "AIR_REPOSITION" or order.get("type") == "MOVE" and order.get("path"))
                    and unit_actions.unit_permission(context, player, unit)):
                unit_actions.clear_move_path(unit)
                changed = True
    return changed


def clear_player_research(context):
    """Pause each queued project and keep its remaining points."""
    world = world_for(context)
    player = session_for(context).player_country
    if player in world.nation_data:
        research_processor.select_research(world.nation_data[player], [], queries.get_tech_tree(context))
