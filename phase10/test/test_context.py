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
