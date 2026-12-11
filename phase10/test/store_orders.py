"""Every order the client will sell the store in, played out on a filled seed.

Shared by test_store_orders.py and tools/check_store_balance.py, so the world
test and the grid check cannot drift into checking different things.

The access rules count AP Points *received*; a player spends them. So nothing
that reasons from the rules -- `can_beat_game`, an all-state sweep, the
spoiler -- can see a store that sells a slot the rules did not budget for.
Those are exactly what was fooled when always_open shipped: every slot in
logic at three points, sold in any order, and a player who bought the wrong one
first left with nothing in reach. This plays the seed the way the client
allows instead.
"""

from __future__ import annotations

from BaseClasses import CollectionState, MultiWorld

from ..client.session import Phase10Session
from ..data import AP_POINT, store_location_name


def stranding_order(multiworld: MultiWorld, player: int = 1) -> tuple[list[int], int] | None:
    """The first purchase order that strands `player`, or None if none does.

    Take every check in reach; when stuck, buy any slot the client's own
    `can_buy` permits, and carry on. Buying is the only choice there is, so the
    state after it depends only on which slots are bought, and each set of them
    is visited once -- at most 2^8, and far fewer in practice.

    An order strands when the client will sell nothing more and either a
    location is left unchecked or the goal is not met by the state itself.
    `has_beaten_game`, never `can_beat_game`: the latter re-sweeps from the
    state, and the re-sweep counts every unbought slot as reachable. That is
    the mistake that made the old checker's 6,750 playthroughs unable to fail.

    Returns (slots in the order bought, locations never reached).
    """
    world = multiworld.worlds[player]
    session = Phase10Session.from_slot_data(world.fill_slot_data())
    store = {slot: multiworld.get_location(store_location_name(slot), player)
             for slot in range(1, session.store_slots + 1)}
    in_store = set(store.values())
    others = [l for l in multiworld.get_locations() if l.item and l not in in_store]
    mine = {l for l in multiworld.get_locations(player) if l.address is not None}

    def is_point(location) -> bool:
        return location.item.name == AP_POINT and location.item.player == player

    def sweep(state: CollectionState, done: set, points: int) -> int:
        moved = True
        while moved:
            moved = False
            for location in others:
                if location not in done and location.can_reach(state):
                    done.add(location)
                    state.collect(location.item, True, location)
                    points += is_point(location)
                    moved = True
        return points

    state, done = CollectionState(multiworld), set()
    points = sweep(state, done, sum(i.name == AP_POINT
                                    for i in multiworld.precollected_items[player]))
    stack = [((), state, done, points)]
    seen: set[frozenset[int]] = set()
    while stack:
        order, state, done, points = stack.pop()
        bought = frozenset(order)
        if bought in seen:
            continue
        seen.add(bought)
        session.items[AP_POINT] = points
        session.bought_slots = set(bought)
        buyable = [s for s in store if s not in bought and session.can_buy(s) is None]
        if not buyable:
            missed = len(mine - done - {store[s] for s in bought})
            if missed or not multiworld.has_beaten_game(state, player):
                return list(order), missed
            continue
        for slot in buyable:
            if bought | {slot} in seen:
                continue
            child, child_done = state.copy(), set(done)
            location = store[slot]
            child.collect(location.item, True, location)
            child_points = sweep(child, child_done, points + is_point(location))
            stack.append((order + (slot,), child, child_done, child_points))
    return None
