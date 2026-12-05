"""Drive the client command path without a server.

The live round trip exercises /play and /auto, but whether a Skip Card reaches
you depends on where the fill happened to put one -- so the dig commands need
covering here rather than by luck.
"""

import random
import unittest

# Importing the client pulls in CommonClient, which calls ModuleUpdate.update()
# at import time -- that prompts for missing optional requirements (kivy and
# friends) and dies on EOF with no stdin. Archipelago's own test/__init__.py
# sets this same flag for the same reason; it has to happen before the import.
import ModuleUpdate

ModuleUpdate.update_ran = True

# Note this alone is not sticky. ModuleUpdate.RequirementsSet.add runs
# `update_ran &= _skip_update` every time a world registers a requirements
# file, so any world discovered after this line flips it back, and the next
# update() call blocks on a prompt that EOFs -- naming whichever world import
# order happened to reach, which is what makes it look random. Run the suite
# with SKIP_REQUIREMENTS_UPDATE=1 to pin it properly; that is read before
# ModuleUpdate loads, which a test module cannot be.

from ..client.context import Phase10CommandProcessor
from ..client.session import Phase10Session
from ..data import PHASE_UNLOCK, SKIP_CARD
from ..game.cards import Color, number_card
from ..game.engine import HandState


class FakeContext:
    """Only what the command processor actually touches."""

    def __init__(self, session: Phase10Session) -> None:
        self.session = session
        self.rng = random.Random(11)
        self.settled: list = []
        self.lines: list[str] = []
        self.save_pending = False

    def report_table(self) -> None:
        """Read out the seats' turns, as the real context does. Without this
        the fake diverges from the thing it stands in for, and a command that
        calls it dies on an attribute rather than being tested."""
        table = self.session.table
        if table is None:
            return
        for who, what in table.drain_log():
            self.lines.append(f"{who} {what}")

    def settle(self, hand, quiet: bool = False) -> None:
        self.settled.append(hand)
        self.session.finish_hand(hand)


class RecordingProcessor(Phase10CommandProcessor):
    def __init__(self, ctx) -> None:
        super().__init__(ctx)
        self.lines: list[str] = []

    def output(self, text: str) -> None:
        self.lines.append(text)


def make(skips: int = 2, phase: int = 1):
    session = Phase10Session.from_slot_data(
        {"goal": 0, "starting_draws": 6, "checks_per_phase": 4}, random.Random(11)
    )
    session.set_items([PHASE_UNLOCK.format(phase)] + [SKIP_CARD] * skips)
    ctx = FakeContext(session)
    return ctx, RecordingProcessor(ctx)


class TestSkipCommands(unittest.TestCase):
    def test_skip_reveals_and_take_keeps(self) -> None:
        ctx, cp = make()
        cp("/play 1")
        hand = ctx.session.hand
        self.assertEqual(hand.skips_in_hand, 2)

        cp("/skip")
        self.assertTrue(hand.dig_pending)
        self.assertTrue(any("top of the pile" in line for line in cp.lines))

        before = len(hand.hand)
        cp("/take 1")
        self.assertFalse(hand.dig_pending)
        self.assertEqual(len(hand.hand), before + 1)
        self.assertEqual(hand.skips_in_hand, 1)
        self.assertEqual(hand.draws_used, 0, "a dig must not spend a draw")

    def test_take_without_a_dig_is_refused(self) -> None:
        ctx, cp = make()
        cp("/play 1")
        cp("/take 0")
        self.assertTrue(any("Play a Skip first" in line for line in cp.lines))

    def test_skip_without_one_in_hand_is_refused(self) -> None:
        ctx, cp = make(skips=0)
        cp("/play 1")
        cp("/skip")
        self.assertTrue(any("no Skip in hand" in line for line in cp.lines))

    def test_hand_readout_advertises_skips(self) -> None:
        ctx, cp = make()
        cp("/play 1")
        self.assertTrue(any("Skip(s) in hand" in line for line in cp.lines))

    def test_status_reports_skips_per_hand(self) -> None:
        ctx, cp = make(skips=3)
        cp("/status")
        self.assertTrue(any("skips per hand 3" in line for line in cp.lines))


class TestPlayCommands(unittest.TestCase):
    def test_auto_finishes_the_hand_and_settles(self) -> None:
        ctx, cp = make(skips=2)
        cp("/play 1")
        cp("/auto")
        self.assertEqual(len(ctx.settled), 1)
        self.assertIsNot(ctx.settled[0].state, HandState.IN_PROGRESS)

    def test_grind_plays_many_rounds(self) -> None:
        ctx, cp = make(skips=1)
        cp("/grind 1 6")
        self.assertEqual(len(ctx.session.game.rounds), 6)
        self.assertTrue(any("Played 6 round(s)" in line for line in cp.lines))

    def test_grind_is_capped(self) -> None:
        ctx, cp = make()
        cp("/grind 1 500")
        self.assertLessEqual(len(ctx.session.game.rounds), 50)

    def test_grind_refuses_mid_round(self) -> None:
        ctx, cp = make()
        cp("/play 1")
        cp("/grind 1 3")
        self.assertTrue(any("Finish the current round first" in line for line in cp.lines))

    def test_grind_reports_only_its_own_rounds(self) -> None:
        # The count was the game's round number, so after earlier rounds a
        # grind that stopped early said it played more than it did.
        ctx, cp = make()
        cp("/grind 1 4")
        cp.lines.clear()
        ctx.session.locked_phase = 2  # Phase Lock: phase 1 is refused at once
        cp("/grind 1 3")
        self.assertTrue(any("Played 0 round(s)" in line for line in cp.lines), cp.lines)

    def test_grind_stops_on_a_locked_phase(self) -> None:
        ctx, cp = make()
        cp("/grind 7 3")
        self.assertEqual(len(ctx.session.game.rounds), 0)
        self.assertTrue(any("not unlocked" in line for line in cp.lines))

    def test_score_reports_the_running_total(self) -> None:
        ctx, cp = make()
        cp("/grind 1 3")
        cp.lines.clear()
        cp("/score")
        self.assertTrue(any("3 rounds" in line and "points total" in line for line in cp.lines))

    def test_score_is_empty_before_play(self) -> None:
        ctx, cp = make()
        cp("/score")
        self.assertTrue(any("No rounds played yet" in line for line in cp.lines))

    def test_status_shows_round_and_score(self) -> None:
        ctx, cp = make()
        cp("/grind 1 2")
        cp.lines.clear()
        cp("/status")
        self.assertTrue(any("round 3" in line and "points" in line for line in cp.lines))

    def test_locked_phase_is_refused(self) -> None:
        ctx, cp = make(phase=1)
        cp("/play 7")
        self.assertTrue(any("not unlocked" in line for line in cp.lines))


class TestSortCommand(unittest.TestCase):
    """`/sort` is the Kivy client's half of the browser's Sort button."""

    def test_sort_orders_the_hand_by_number(self) -> None:
        ctx, cp = make()
        cp("/play 1")
        ranks = [c.rank for c in ctx.session.hand.hand if c.is_number]
        cp("/sort")
        sorted_ranks = [c.rank for c in ctx.session.hand.hand if c.is_number]
        self.assertEqual(sorted_ranks, sorted(ranks))
        self.assertTrue(any("sorted by number" in line for line in cp.lines))

    def test_sort_c_groups_the_colours(self) -> None:
        ctx, cp = make()
        cp("/play 1")
        cp("/sort c")
        colours = [c.color for c in ctx.session.hand.hand if c.is_number]
        # Grouped means each colour forms one unbroken run, so the list of
        # colours with repeats collapsed has no colour in it twice.
        runs = [colour for i, colour in enumerate(colours)
                if i == 0 or colours[i - 1] != colour]
        self.assertEqual(len(runs), len(set(runs)), f"a colour was split up: {colours}")
        self.assertTrue(any("sorted by colour" in line for line in cp.lines))

    def test_the_specials_sort_to_the_end(self) -> None:
        ctx, cp = make(skips=2)
        cp("/play 1")
        cp("/sort")
        tail = ctx.session.hand.hand[-2:]
        self.assertTrue(all(c.is_skip for c in tail), "the two Skips should be last")

    def test_sorting_spends_no_draw_and_ends_no_turn(self) -> None:
        ctx, cp = make()
        cp("/play 1")
        hand = ctx.session.hand
        cp("/sort")
        self.assertEqual(hand.draws_used, 0)
        self.assertFalse(hand.drew_this_turn)
        self.assertIs(hand.state, HandState.IN_PROGRESS)

    def test_sorting_without_a_hand_says_so(self) -> None:
        ctx, cp = make()
        cp("/sort")
        self.assertTrue(any("No hand" in line for line in cp.lines))


def laid_with_cards_left(starting_draws: int = 6):
    """Solo phase 1 laid down from a known hand, with two cards still held."""
    session = Phase10Session.from_slot_data(
        {"goal": 0, "starting_draws": starting_draws, "checks_per_phase": 4,
         "opponents": 0},
        random.Random(11),
    )
    session.set_items([PHASE_UNLOCK.format(1)])
    ctx = FakeContext(session)
    cp = RecordingProcessor(ctx)
    cp("/play 1")
    hand = session.hand
    hand.hand[:] = [number_card(r, c) for r in (7, 5)
                    for c in (Color.RED, Color.BLUE, Color.GREEN)]
    hand.hand += [number_card(1, Color.YELLOW), number_card(12, Color.YELLOW)]
    options = hand.lay_down_options()
    cp("/lay" if len(options) == 1 else "/lay 1")
    return ctx, cp, hand


class TestMovesThatEndTheRound(unittest.TestCase):
    def test_laying_down_with_cards_left_does_not_settle(self) -> None:
        ctx, cp, hand = laid_with_cards_left()
        self.assertTrue(hand.laid)
        self.assertIs(hand.state, HandState.IN_PROGRESS)
        self.assertEqual(ctx.settled, [])
        self.assertEqual(ctx.session.game.rounds, [])

    def test_a_round_that_ends_cleared_after_a_discard_is_settled(self) -> None:
        # Laid down, then play on until the draw budget runs out. That ends the
        # round PHASE_LAID on a discard, which used to be left unsettled.
        ctx, cp, hand = laid_with_cards_left(starting_draws=2)
        for _ in range(10):
            if hand.state is not HandState.IN_PROGRESS:
                break
            cp("/draw")
            cp("/discard 0")
        self.assertIsNot(hand.state, HandState.IN_PROGRESS)
        self.assertEqual(ctx.settled, [hand])
        self.assertEqual(len(ctx.session.game.rounds), 1)
        self.assertTrue(ctx.session.game.rounds[0].cleared)

    def test_going_out_by_discarding_the_last_card_is_settled(self) -> None:
        ctx, cp, hand = laid_with_cards_left()
        cp("/draw")
        # Keep only one card, so the discard sheds the last of the hand.
        hand.hand[:] = hand.hand[:1]
        cp("/discard 0")
        self.assertIs(hand.state, HandState.WENT_OUT)
        self.assertEqual(ctx.settled, [hand])
        self.assertTrue(ctx.session.game.rounds[0].went_out)


class TestDenyCommand(unittest.TestCase):
    def thrown(self):
        """A deny-mode hand that has just discarded a Skip at a full table."""
        session = Phase10Session.from_slot_data(
            {"goal": 0, "starting_draws": 6, "checks_per_phase": 4,
             "opponents": 3, "skip_mode": "deny"},
            random.Random(11),
        )
        session.set_items([PHASE_UNLOCK.format(1), SKIP_CARD])
        ctx = FakeContext(session)
        cp = RecordingProcessor(ctx)
        cp("/play 1")
        hand = session.hand
        cp("/draw")
        skip = next(i for i, c in enumerate(hand.hand) if c.is_skip)
        cp(f"/discard {skip}")
        return ctx, cp, hand

    def test_a_thrown_skip_asks_who_misses_a_turn(self) -> None:
        ctx, cp, hand = self.thrown()
        self.assertTrue(hand.deny_pending)
        self.assertTrue(any("/deny" in line for line in cp.lines))

    def test_deny_names_the_seat_and_frees_the_hand(self) -> None:
        # Nothing in the client could aim the Skip, so every later draw and
        # discard was refused and the round could never end.
        ctx, cp, hand = self.thrown()
        target = hand.pending_deny[1]
        cp("/deny 2")
        self.assertFalse(hand.deny_pending)
        denied = [e.detail.get("seat") for e in hand.events if e.kind == "skip_denied"]
        self.assertEqual(denied, [target.name])
        self.assertTrue(any(f"{target.name} will miss a turn" in line for line in cp.lines))
        cp("/draw")
        self.assertTrue(hand.drew_this_turn or hand.state is not HandState.IN_PROGRESS)

    def test_deny_out_of_range_is_refused(self) -> None:
        ctx, cp, hand = self.thrown()
        for bad in ("0", "-1", "9", "x"):
            cp(f"/deny {bad}")
            self.assertTrue(hand.deny_pending, bad)


class TestPositions(unittest.TestCase):
    def test_lay_zero_and_negatives_are_refused(self) -> None:
        # 0 - 1 is -1, which Python reads as the last option: /lay 0 laid the
        # phase down with a choice the player never made.
        session = Phase10Session.from_slot_data(
            {"goal": 0, "starting_draws": 6, "checks_per_phase": 4, "opponents": 0},
            random.Random(11),
        )
        session.set_items([PHASE_UNLOCK.format(1)])
        ctx = FakeContext(session)
        cp = RecordingProcessor(ctx)
        cp("/play 1")
        hand = session.hand
        hand.hand[:] = [number_card(r, c) for r in (7, 5)
                        for c in (Color.RED, Color.BLUE, Color.GREEN)]
        hand.hand += [number_card(1, Color.YELLOW), number_card(12, Color.YELLOW)]
        self.assertGreater(len(hand.lay_down_options()), 1)
        for bad in ("0", "-1"):
            cp(f"/lay {bad}")
            self.assertFalse(hand.laid, bad)

    def test_hit_zero_is_refused(self) -> None:
        ctx, cp, hand = laid_with_cards_left()
        hand.hand.append(number_card(7, Color.YELLOW))
        before = len(hand.hand)
        cp("/hit 0")
        self.assertEqual(len(hand.hand), before)
        self.assertTrue(any("Pick a group" in line for line in cp.lines))

    def test_discard_negative_is_refused(self) -> None:
        ctx, cp = make()
        cp("/play 1")
        hand = ctx.session.hand
        cp("/draw")
        before = list(hand.hand)
        cp("/discard -1")
        self.assertEqual(hand.hand, before)


class TestPhaseRange(unittest.TestCase):
    def test_a_bad_phase_names_the_real_range(self) -> None:
        # The world ships twenty phases; the message said ten.
        from ..data import PHASE_COUNT
        ctx, cp = make()
        cp("/play 99")
        cp("/grind 99")
        refusals = [line for line in cp.lines if "phase number" in line]
        self.assertEqual(len(refusals), 2)
        self.assertTrue(all(f"1 to {PHASE_COUNT}" in line for line in refusals))


class TestMulliganCommand(unittest.TestCase):
    def test_a_spent_mulligan_is_saved_at_once(self) -> None:
        # Spending one never asked for a save, so a reconnect before the hand
        # settled restored the Mulligan as unspent.
        from ..data import MULLIGAN
        session = Phase10Session.from_slot_data(
            {"goal": 0, "starting_draws": 6, "checks_per_phase": 4}, random.Random(11))
        session.set_items([PHASE_UNLOCK.format(1), MULLIGAN])
        ctx = FakeContext(session)
        cp = RecordingProcessor(ctx)
        cp("/play 1")
        cp("/mulligan")
        self.assertEqual(session.mulligans_used, 1)
        self.assertTrue(ctx.save_pending)
