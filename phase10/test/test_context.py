"""The real client context, driven without a server.

Covers what the context does around a connection -- when it sends, and what
it carries from one slot to the next -- which the command tests' fake context
cannot reach.
"""

import asyncio
import unittest

# See test_client_commands: CommonClient runs ModuleUpdate at import time.
import ModuleUpdate

ModuleUpdate.update_ran = True

from ..client.context import Phase10Context
from ..client.session import Phase10Session


class OpenSocket:
    closed = False


class OpenServer:
    socket = OpenSocket()


def context() -> Phase10Context:
    ctx = Phase10Context(None, None)
    ctx.sent: list = []

    async def send_msgs(msgs):
        ctx.sent.extend(msgs)

    async def check_locations(locations):
        ctx.sent.append({"cmd": "LocationChecks", "locations": list(locations)})

    async def send_death(text=""):
        ctx.sent.append({"cmd": "Bounce", "tags": ["DeathLink"]})

    ctx.send_msgs = send_msgs
    ctx.check_locations = check_locations
    ctx.send_death = send_death
    return ctx


async def one_pass(ctx: Phase10Context) -> None:
    """Run the client loop just long enough for one pass."""
    async def stop():
        await asyncio.sleep(0.05)
        ctx.exit_event.set()
    await asyncio.gather(ctx.phase10_loop(), stop())
    ctx.exit_event.clear()


class TestSendingWaitsForTheLogin(unittest.IsolatedAsyncioTestCase):
    async def test_nothing_goes_out_on_an_open_socket_before_connected(self) -> None:
        # After a reconnect the socket is open before the room says Connected,
        # and the server drops LocationChecks and Set from a client that has
        # not logged in. The queue was drained into that gap and lost.
        ctx = context()
        ctx.server = OpenServer()
        ctx.slot = None
        ctx.pending_locations = [101, 102]
        ctx.score_deaths_pending = [500]
        ctx.restore_state = "done"
        ctx.save_pending = True
        await one_pass(ctx)
        self.assertEqual(ctx.sent, [])
        self.assertEqual(ctx.pending_locations, [101, 102])
        self.assertEqual(ctx.score_deaths_pending, [500])
        self.assertTrue(ctx.save_pending)

    async def test_the_queue_goes_out_once_logged_in(self) -> None:
        ctx = context()
        ctx.server = OpenServer()
        ctx.slot = 1
        ctx.team = 0
        ctx.pending_locations = [101]
        await one_pass(ctx)
        self.assertIn({"cmd": "LocationChecks", "locations": [101]}, ctx.sent)
        self.assertEqual(ctx.pending_locations, [])


class TestNothingCarriesToTheNextSlot(unittest.IsolatedAsyncioTestCase):
    async def test_a_goal_is_forgotten_with_the_room(self) -> None:
        # CommonClient sends CLIENT_GOAL on Connected while finished_game is
        # set, so the next slot connected to was marked complete on arrival.
        ctx = context()
        ctx.finished_game = True
        ctx.reset_server_state()
        self.assertFalse(ctx.finished_game)

    async def test_a_slot_without_deathlink_drops_the_tag(self) -> None:
        ctx = context()
        ctx.tags.add("DeathLink")
        ctx.slot, ctx.team = 2, 0
        ctx.on_package("Connected", {"slot_data": {"goal": 0, "death_link": False}})
        self.assertTrue(ctx.tags_pending)
        ctx.server = OpenServer()
        await one_pass(ctx)
        self.assertNotIn("DeathLink", ctx.tags)

    async def test_a_death_cannot_take_a_hand_on_a_slot_without_deathlink(self) -> None:
        from ..data import PHASE_UNLOCK
        from ..game.engine import HandState
        ctx = context()
        ctx.session = Phase10Session.from_slot_data({"goal": 0, "death_link": False})
        ctx.session.set_items([PHASE_UNLOCK.format(1)])
        hand = ctx.session.start_hand(1)
        ctx.on_deathlink({"source": "Someone", "time": 0})
        self.assertIs(hand.state, HandState.IN_PROGRESS)
