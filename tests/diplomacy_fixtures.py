"""Shared diplomacy fixtures: trade terms by resource."""

from map_logic.diplomacy import deal


def trade_terms(proposer, target, *, puppet=None, **amounts):
    """A trade from amounts such as give_materials=500, take_fuel=200, as the proposer sees them.

    `puppet` names the country that becomes the other one's puppet.
    """
    clauses = []
    for key, amount in amounts.items():
        way, resource = key.split("_")
        giver, receiver = (proposer, target) if way == "give" else (target, proposer)
        clauses.append(deal.resources_clause(giver, receiver, resource, amount))
    if puppet is not None:
        clauses.append(deal.puppet_clause(target if puppet == proposer else proposer, puppet))
    return deal.new(deal.KIND_TRADE, [proposer], [target], clauses)
