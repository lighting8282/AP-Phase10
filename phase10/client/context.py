"""Archipelago client for AP_10.

The game is played through commands in the client console rather than a bespoke
GUI -- a card game reads fine as text, and it keeps everything in one process
with no rendering layer to maintain.

Commands run on the UI thread while sending is async, so checks are queued here
and drained by phase10_loop rather than awaited inline.
"""

from __future__ import annotations

import asyncio
import random
from typing import Any

from CommonClient import (
    ClientCommandProcessor,
    CommonContext,
    logger,
    server_loop,
)
from Utils import async_start
from NetUtils import ClientStatus

from ..data import (
    BUFF_SKIP, BUFF_WILD, BUFFS, GAME_NAME, LOCATION_NAME_TO_ID, PHASE_COUNT,
    buff_price, store_location_name,
)
from ..game.autoplay import play_out
from ..game.engine import SORT_BY_COLOR, SORT_BY_RANK, HandState
from ..game.phases import PHASES, describe_meld, phase_description
from .session import Phase10Session, read_score_record, score_key


def render_hand(hand) -> str:
    return "  ".join(f"[{i}]{card}" for i, card in enumerate(hand.hand))


def render_group(index: int, group) -> str:
    cards = " ".join(str(c) for c in group)
    return f"  group {index}  {cards}"


def at_position(text: str, count: int, first: int = 0) -> int:
    """The list index a typed position names, counting from `first`.

    Refuses anything outside the list rather than letting Python's negative
    indexing through: `/lay 0` used to lay the last option down, unasked.
    """
    index = int(text) - first
    if not 0 <= index < count:
        raise IndexError(text)
    return index


class Phase10CommandProcessor(ClientCommandProcessor):
    ctx: Phase10Context

    def _after_acting(self) -> None:
        """Read out the seats' turns, then show the hand.

        Only the commands that can end a turn call this -- the table cannot
        have moved after any other, and /hand on its own should not have the
        side effect of consuming the account.
        """
        self.ctx.report_table()
        self._cmd_hand()

    def _after_move(self, hand) -> None:
        """Settle the hand if the move just ended it, else hand the turn on.

        Any move can end the round -- throwing or laying your last card, the
        draw budget running out behind a discard, a seat going out while you
        waited -- and an ended round has to be settled to be recorded. Testing
        for FAILED alone left a round that ended cleared on the game with no
        result, no checks and no save. The browser settles on anything but
        in-progress, and so does this.
        """
        if hand.state is HandState.IN_PROGRESS:
            self._after_acting()
        else:
            self.ctx.settle(hand)

    def _require_hand(self):
        hand = self.ctx.session.hand
        if hand is None or hand.state is not HandState.IN_PROGRESS:
            self.output("No hand in progress. Start one with /play <phase>.")
            return None
        return hand

    def _cmd_phases(self) -> None:
        """List every phase, what it needs, and whether it is available."""
        s = self.ctx.session
        unlocked = s.unlocked_phases
        for phase in range(1, PHASE_COUNT + 1):
            if phase in s.cleared_phases:
                mark = "done"
            elif phase in unlocked:
                mark = "open"
            else:
                mark = "  --"
            self.output(f"  {mark}  Phase {phase:>2}: {phase_description(phase)}")

    def _cmd_scores(self) -> None:
        """Your score beside the other AP_10 players in the room."""
        mine = self.ctx.session.score_record()
        self.output(f"You: {mine['score']} pts, {mine['cleared']} cleared, {mine['won']} won")
        if not self.ctx.rivals:
            self.output(f"Nobody else in this room is playing {GAME_NAME}.")
            return
        for name, record in sorted(self.ctx.rivals.values(),
                                   key=lambda r: r[1]["score"] if r[1] else float("inf")):
            self.output(f"{name}: {record['score']} pts, {record['cleared']} cleared, "
                        f"{record['won']} won" if record else f"{name}: not started")

    def _cmd_status(self) -> None:
        """Show the deck and draw budget your items have built."""
        s = self.ctx.session
        c = s.config
        self.output(
            f"hand size {c.hand_size} | wilds in deck {c.wilds_in_deck} "
            f"| draws per hand {c.max_draws} | skips per hand {c.starting_skips}"
        )
        self.output(
            f"phases unlocked {len(s.unlocked_phases)}/{PHASE_COUNT} "
            f"| cleared {len(s.cleared_phases)}/{PHASE_COUNT} | hands won {s.hands_won}"
        )
        self.output(
            f"round {s.game.round_number} | {s.hands_won} won | "
            f"{s.total_score} points (lower is better)"
            + (f" | next score mark {s.next_score_mark}"
               if s.death_link or s.score_traps else "")
        )
        if s.mulligans_left or s.score_reduction:
            self.output(
                f"mulligans {s.mulligans_left} | "
                f"score reduction -{s.score_reduction}"
            )
        if s.locked_phase:
            self.output(f"Phase Lock: you must replay Phase {s.locked_phase}.")

    def _cmd_play(self, phase: str) -> None:
        """Start a hand for the given phase. Usage: /play 3"""
        try:
            number = int(phase)
            if number not in PHASES:
                raise ValueError
        except ValueError:
            self.output(f"Give a phase number from 1 to {PHASE_COUNT}.")
            return
        try:
            self.ctx.session.start_hand(number)
        except ValueError as e:
            self.output(str(e))
            return
        self.output(f"Phase {number}: {phase_description(number)}")
        self._cmd_hand()

    def _cmd_sort(self, order: str = "") -> None:
        """Sort your hand. `/sort` by number, `/sort c` by colour.

        Not a move: it costs no draw and does not end your turn.
        """
        hand = self._require_hand()
        if hand is None:
            return
        chosen = SORT_BY_COLOR if order.lower().startswith("c") else SORT_BY_RANK
        hand.sort_hand(chosen)
        self.output(f"sorted by {'colour' if chosen == SORT_BY_COLOR else 'number'}")
        self._cmd_hand()

    def _cmd_move(self, source: str, target: str) -> None:
        """Move a card to another position. Usage: /move 2 5

        Positions start at 0, as in /discard. Not a move: it costs no draw and
        does not end your turn.
        """
        hand = self._require_hand()
        if hand is None:
            return
        try:
            card = hand.hand[int(source)]
            hand.move_card(int(source), int(target))
        except (ValueError, IndexError):
            self.output(f"Pick positions between 0 and {len(hand.hand) - 1}.")
            return
        self.output(f"moved {card} to position {int(target)}")

    def _cmd_hand(self) -> None:
        """Show your hand, the discard top, and your remaining draws."""
        hand = self.ctx.session.hand
        if hand is None:
            self.output("No hand in progress. Start one with /play <phase>.")
            return
        self.output(render_hand(hand))
        self.output(
            f"discard top {hand.discard_top} | draws left {hand.draws_left} "
            f"| stock {len(hand.stock)}"
        )
        seats = self.ctx.session.seats
        if seats:
            racing = ", ".join(
                f"{s.name} p{s.phase}"
                + ("!" if s.laid_down else f"({len(s.hand)})")
                for s in seats
            )
            self.output(f"table: {racing}    -- /table for detail")
        if hand.deny_pending:
            self.output("Your Skip is down. Who misses their turn? /deny <n>")
            for index, seat in enumerate(hand.pending_deny, 1):
                doing = (f"down, {len(seat.hand)} left to shed" if seat.laid_down
                         else f"building, {len(seat.hand)} cards")
                self.output(f"  [{index}] {seat.name} - {doing}")
        elif hand.skips_in_hand:
            what = ("discard one, then /deny picks who misses a turn"
                    if hand.config.skip_mode == "deny" else "/skip digs for free")
            self.output(f"{hand.skips_in_hand} Skip(s) in hand -- {what}")
        if not hand.laid and hand.can_lay_down():
            self.output("You can lay this phase down now: /lay")
        if hand.laid and hand.hittable():
            self.output(f"{len(hand.hittable())} group(s) will take a card -- /hit")

    def _cmd_draw(self, source: str = "") -> None:
        """Draw a card. Plain /draw takes stock, /draw d takes the discard."""
        hand = self._require_hand()
        if hand is None:
            return
        try:
            card = hand.draw(from_discard=source.lower().startswith("d"))
        except RuntimeError as e:
            self.output(str(e))
            return
        self.output(f"drew {card}")
        self._cmd_hand()

    def _cmd_discard(self, index: str) -> None:
        """Discard by position. Usage: /discard 4"""
        hand = self._require_hand()
        if hand is None:
            return
        try:
            card = hand.hand[at_position(index, len(hand.hand))]
        except (ValueError, IndexError):
            self.output(f"Pick a position between 0 and {len(hand.hand) - 1}.")
            return
        try:
            hand.discard_card(card)
        except RuntimeError as e:
            self.output(str(e))
            return
        self.output(f"discarded {card}")
        self._after_move(hand)

    def _cmd_skip(self) -> None:
        """Play a Skip.

        What that does depends on the seed: it denies the next player a turn,
        or it digs three off the stock for you to keep one of with /take <i>.
        """
        hand = self._require_hand()
        if hand is None:
            return
        try:
            options = hand.play_skip()
        except RuntimeError as e:
            self.output(str(e))
            return

        if hand.config.skip_mode == "deny":
            # Nothing was revealed, so there is nothing to choose. The table
            # says who it cost, where the turn would have been.
            self._after_acting()
            return

        shown = "  ".join(f"[{i}]{c}" for i, c in enumerate(options))
        self.output(f"top of the pile: {shown}")
        self.output("Keep one with /take <i>; the rest go to the bottom.")

    def _cmd_deny(self, choice: str = "") -> None:
        """Say who misses a turn, after discarding a Skip. Usage: /deny 2

        In deny mode a discarded Skip holds the turn open until you name a
        seat. Without this command nothing in this client could name one, so
        the hand refused every draw and discard and could not be finished.
        """
        hand = self._require_hand()
        if hand is None:
            return
        if not hand.deny_pending:
            self.output("No Skip to aim. Discard a Skip first.")
            return
        try:
            number = int(choice)
            if number < 1:
                raise IndexError
            target = hand.deny_seat(number - 1)
        except (ValueError, IndexError):
            self.output(f"Pick a seat from 1 to {len(hand.pending_deny)}.")
            return
        self.output(f"{target.name} will miss a turn.")
        self._after_move(hand)

    def _cmd_take(self, index: str) -> None:
        """Keep one of the cards a Skip revealed. Usage: /take 1"""
        hand = self.ctx.session.hand
        if hand is None or not hand.dig_pending:
            self.output("Nothing revealed. Play a Skip first with /skip.")
            return
        try:
            card = hand.take_dug(int(index))
        except (ValueError, IndexError) as e:
            self.output(str(e) if isinstance(e, IndexError) else "Give a number.")
            return
        self.output(f"kept {card}")
        self._after_move(hand)

    def _cmd_hit(self, target: str = "") -> None:
        """Play a card onto a group on the table. Usage: /hit 2

        With no argument, lists what you could play onto. The card is chosen
        for you -- naturals before wilds, then the most expensive -- because
        for a set any match is interchangeable and for a run usually only one
        rank fits at all.
        """
        hand = self._require_hand()
        if hand is None:
            return
        if not hand.laid:
            self.output("Lay your own phase down first, then you can hit.")
            return

        targets = hand.hittable()
        if not targets:
            self.output("Nothing in your hand fits anything on the table.")
            return

        if not target:
            self.output("You can play onto:")
            for index, meld in enumerate(targets, 1):
                fits = [c for c in hand.hand if meld.accepts(c)]
                self.output(f"  [{index}] {meld}   <- {' '.join(str(c) for c in fits)}")
            self.output("Play one with /hit <number>.")
            return

        try:
            meld = targets[at_position(target, len(targets), first=1)]
        except (ValueError, IndexError):
            self.output(f"Pick a group from 1 to {len(targets)}.")
            return

        playable = sorted(
            (c for c in hand.hand if meld.accepts(c)),
            key=lambda c: (c.is_wild, -c.points),
        )
        hand.hit(playable[0], meld)
        self.output(f"Played {playable[0]} onto {meld}.")
        if hand.state is not HandState.IN_PROGRESS:
            self.ctx.settle(hand)
        else:
            self._cmd_hand()

    def _cmd_table(self) -> None:
        """Show the computer players: their phase, and how close they are."""
        session = self.ctx.session
        if not session.opponents:
            self.output("No opponents -- this is the solo game.")
            return
        seats = session.seats
        if not seats:
            if session.opponent_phase == "match":
                self.output(f"{session.opponents} opponent(s) will be seated when you "
                            f"start a hand, playing the same phase as you.")
            else:
                self.output(
                    f"{session.opponents} opponent(s) will be seated when you "
                    f"start a hand. Phases: "
                    + ", ".join(str(p) for p in session.opponent_phases)
                )
            return
        for seat in seats:
            if seat.went_out:
                state = "went out"
            elif seat.laid_down:
                state = f"laid down, shedding {len(seat.hand)}"
            else:
                state = f"building, {len(seat.hand)} cards"
            self.output(f"  {seat.name:<4} phase {seat.phase:>2}  {state}")

    def _cmd_store(self) -> None:
        """List the store: what each slot costs and whether you can buy it."""
        s = self.ctx.session
        if not s.store_slots:
            self.output("This seed has no store.")
            return
        self.output(f"AP Points: {s.points_left} unspent of {s.points} received")
        for slot in range(1, s.store_slots + 1):
            price = s.store_price(slot)
            if slot in s.bought_slots:
                mark, why = "done", ""
            else:
                refusal = s.can_buy(slot)
                mark = "  --" if refusal else " buy"
                why = f"  ({refusal})" if refusal else ""
            # What is on the shelf, when the room has said. Without it the
            # slots differ only by price, and which slot to spend on *is* the
            # item behind it.
            stock = self.ctx.store_stock.get(
                LOCATION_NAME_TO_ID.get(store_location_name(slot)))
            shelf = ""
            if stock:
                who = "" if stock["mine"] else f" -> {stock['receiver']}"
                star = " *" if stock["progression"] else ""
                shelf = f"  [{stock['name']}{who}{star}]"
            # An always-open store has nothing to wait for, so no "opens at".
            gate = s.store_gate(slot)
            opens = f"  opens at {gate}" if gate else ""
            self.output(f"  {mark}  Slot {slot}: {price} point(s)"
                        f"{opens}{shelf}{why}")
        # The rebuyable half, reported with what is actually spendable rather
        # than with what is unspent: the slots you have not bought are owed
        # their prices, because the seed's logic reasons about points received
        # and cannot model a currency being spent.
        budget = s.buff_points_left
        reserved = s.points_reserved
        held = (f"  ({reserved} held for the {s.slots_left} slot(s) left)"
                if reserved else "")
        earned = s.card_points_earned
        from_play = f", {earned} earned by going out" if earned else ""
        self.output(f"One-use cards: {budget} point(s) to spend{held}{from_play}")
        for buff in BUFFS:
            refusal = s.can_buy_buff(buff)
            mark = "  --" if refusal else " buy"
            bought = s.buffs_bought.get(buff, 0)
            so_far = f"  bought x{bought}" if bought else ""
            why = f"  ({refusal})" if refusal else ""
            self.output(f"  {mark}  {buff}: {buff_price(buff)} point(s)"
                        f"{so_far}{why}")

    def _cmd_buy(self, slot: str) -> None:
        """Buy a store slot, or a one-use card. Usage: /buy <slot|wild|skip>"""
        session = self.ctx.session
        # A word rather than a number is a card. Matched on the short name so
        # the command stays typeable mid-turn, which is when it is wanted.
        wanted = {"wild": BUFF_WILD, "skip": BUFF_SKIP}.get(slot.strip().lower())
        if wanted is not None:
            try:
                card = session.buy_buff(wanted)
            except RuntimeError as err:
                self.output(str(err))
                return
            self.ctx.save_pending = True
            self.output(f"Bought a {wanted}. {card} is in your hand; "
                        f"{session.buff_points_left} point(s) left for cards.")
            return
        try:
            number = int(slot)
        except ValueError:
            self.output("Usage: /buy <slot>, /buy wild or /buy skip")
            return
        try:
            location = session.buy_slot(number)
        except RuntimeError as err:
            self.output(str(err))
            return
        self.ctx.pending_locations.append(location)
        self.ctx.save_pending = True
        self.output(f"Bought slot {number}. {session.points_left} point(s) left.")

    def _cmd_mulligan(self) -> None:
        """Throw back a dead opening hand and deal a fresh one."""
        session = self.ctx.session
        refusal = session.can_mulligan()
        if refusal:
            self.output(refusal)
            return
        session.use_mulligan()
        # Saved now, not at the next settle: a reconnect before then would
        # restore the Mulligan as unspent.
        self.ctx.save_pending = True
        self.output(f"Mulligan spent -- fresh hand. {session.mulligans_left} left.")
        self._cmd_hand()

    def _cmd_lay(self, choice: str = "") -> None:
        """Lay the phase down. With several ways to spend a wild, /lay lists
        them and /lay <n> picks one."""
        hand = self._require_hand()
        if hand is None:
            return
        options = hand.lay_down_options()
        if not options:
            self.output(f"Phase {hand.phase} is not satisfiable from your hand yet.")
            return

        picked = None
        if choice:
            try:
                picked = options[at_position(choice, len(options), first=1)]
            except (ValueError, IndexError):
                self.output(f"Pick 1 to {len(options)}.")
                return
        elif len(options) == 1:
            picked = options[0]
        else:
            # The choice decides what the group will take afterwards, so it is
            # worth stopping for rather than picking silently.
            self.output("More than one way to spend your wild:")
            for i, option in enumerate(options, 1):
                self.output(f"  {i}. {option.description}")
            self.output("Choose with /lay <n>.")
            return

        try:
            layout = hand.lay_down(picked)
        except RuntimeError as e:
            self.output(str(e))
            return
        for i, group in enumerate(layout, 1):
            self.output(render_group(i, group))
        # Laying down only ends the round when it empties your hand. Settling
        # an unfinished one tallied every seat's hand mid-round, moved the
        # seats up a phase, and then raised "round is still in progress".
        self._after_move(hand)

    def _cmd_auto(self) -> None:
        """Play the current hand out with the built-in greedy player."""
        hand = self._require_hand()
        if hand is None:
            return
        play_out(hand)
        if hand.layout:
            for i, group in enumerate(hand.layout, 1):
                self.output(render_group(i, group))
        self.ctx.settle(hand)

    def _cmd_grind(self, phase: str, count: str = "5") -> None:
        """Autoplay several rounds of a phase. Usage: /grind 2 10

        The Hands Won milestones run to thirty; clicking through that by hand
        is not a game.

        Commands are synchronous while sending is not, so a long grind blocks
        the loop that drains checks -- every round in one grind plays with the
        deck you started it with, and items earned along the way only apply
        afterwards. Short grinds keep the two closer together.
        """
        try:
            number, rounds = int(phase), int(count)
        except ValueError:
            self.output("Usage: /grind <phase> [rounds]")
            return
        if number not in PHASES:
            self.output(f"Give a phase number from 1 to {PHASE_COUNT}.")
            return
        rounds = max(1, min(rounds, 50))

        session = self.ctx.session
        if session.hand is not None:
            self.output("Finish the current round first.")
            return

        won = played = 0
        for _ in range(rounds):
            refusal = session.can_play(number)
            if refusal:
                self.output(refusal)
                break
            hand = session.start_hand(number)
            play_out(hand)
            self.ctx.settle(hand, quiet=True)
            played += 1
            if session.last_result and session.last_result.cleared:
                won += 1

        # Counted, not read off the round number: that includes every round
        # played before this grind, so a grind stopped early overstated itself.
        self.output(f"Played {played} round(s), won {won}.")
        self._cmd_score()

    def _cmd_score(self) -> None:
        """Show the scorecard: recent rounds and the running total."""
        session = self.ctx.session
        for line in session.game.scorecard():
            self.output(line)
        # The scorecard reports what each round actually cost; reductions are
        # shown as their own line rather than folded into the rounds, so the
        # history stays honest about what was played.
        if session.score_reduction:
            self.output(
                f"  Score Reduction  -{session.score_reduction} "
                f"-> {session.total_score} points"
            )

class Phase10Context(CommonContext):
    game = GAME_NAME
    items_handling = 0b111  # full remote
    command_processor = Phase10CommandProcessor

    def __init__(self, server_address: str | None = None, password: str | None = None) -> None:
        super().__init__(server_address, password)
        self.session = Phase10Session()
        self.rng = random.Random()
        self.pending_locations: list[int] = []
        self.goal_sent = False
        # "needed" -> ask, "requested" -> waiting, "done" -> safe to save.
        # Saving before the restore lands would overwrite a real scorecard
        # with the empty one we just built from slot_data.
        self.restore_state = "needed"
        self.save_pending = False
        #: Deaths owed to the room, by the score threshold that earned each.
        #: A list, not a flag: a /grind can cross two before the loop sends.
        self.score_deaths_pending: list[int] = []
        self.tags_pending = False
        #: What each store slot is holding, by location id, once the room has
        #: been asked. Empty until the scout lands, and the store reads that as
        #: "not known yet" rather than as "nothing there".
        self.store_stock: dict[int, dict[str, Any]] = {}
        #: The other AP_10 players in the room, by slot: (name, the score
        #: record they last published or None). Empty when alone.
        self.rivals: dict[int, tuple[str, dict | None]] = {}

    @property
    def logged_in(self) -> bool:
        """Whether the room will act on what this client sends.

        An open socket is not enough: after a reconnect it is open before the
        room has said Connected, and the server silently drops LocationChecks,
        Get and Set from a client that has not logged in. Sending queued checks
        into that gap lost them for good, and a queued death raised on the
        empty slot and killed this loop.
        """
        return bool(self.server and not self.server.socket.closed
                    and self.slot is not None)

    @property
    def save_key(self) -> str:
        """Data Storage key for this slot's scorecard."""
        return f"phase10_game_{self.team}_{self.slot}"

    def reset_server_state(self) -> None:
        """Forget the last room, including that its goal was reached.

        CommonClient sends CLIENT_GOAL on every Connected while
        `finished_game` is set, and never clears it -- so after a goal, a
        /connect to another slot reported that slot complete on arrival. A
        reconnect to the same slot loses nothing: the loop re-sends the goal
        once the restored scorecard says it is met.
        """
        super().reset_server_state()
        self.finished_game = False

    async def server_auth(self, password_requested: bool = False) -> None:
        if password_requested and not self.password:
            await super().server_auth(password_requested)
        await self.get_username()
        await self.send_connect(game=self.game)

    def on_package(self, cmd: str, args: dict[str, Any]) -> None:
        if cmd == "Connected":
            self.session = Phase10Session.from_slot_data(
                args.get("slot_data", {}), self.rng
            )
            self.goal_sent = False
            self.restore_state = "needed"
            self.save_pending = False
            # Always, not only when this slot has DeathLink on: the tag
            # outlives the connection, so a slot without it has to take it
            # off again or it is sent the last slot's deaths.
            self.tags_pending = True
            self.sync_items()
            self.scout_store()
            self.watch_rivals()
            logger.info("Connected. /phases to see what you can play, /play <n> to start.")
        elif cmd == "ReceivedItems":
            self.sync_items()
        elif cmd == "LocationInfo":
            self.read_store_stock(args.get("locations", []))
        elif cmd == "Retrieved":
            keys = args.get("keys", {})
            self.restore_from(keys)
            self.read_rivals(keys)
        elif cmd == "SetReply":
            self.read_rivals({args.get("key"): args.get("value")})

    def watch_rivals(self) -> None:
        """Read the other AP_10 players' published scores, and ask to be told
        when they change. Each client writes a small public record beside its
        private save; a player who has not played yet has none."""
        self.rivals = {
            slot: (info.name, None)
            for slot, info in self.slot_info.items()
            if info.game == GAME_NAME and slot != self.slot
        }
        if not self.rivals:
            return
        keys = [score_key(self.team, slot) for slot in self.rivals]
        async_start(self.send_msgs([{"cmd": "Get", "keys": keys},
                                    {"cmd": "SetNotify", "keys": keys}]))

    def read_rivals(self, keys: dict[str, Any]) -> None:
        for slot, (name, _) in list(self.rivals.items()):
            key = score_key(self.team, slot)
            if key in keys:
                self.rivals[slot] = (name, read_score_record(keys[key]))

    def scout_store(self) -> None:
        """Ask the room what each store slot is holding.

        A shop that will not say what is on the shelf is a shop you cannot shop
        in: the decision the store offers -- which slot to spend a point on --
        *is* the item behind it, and without this the slots differ only by
        price. This is the ordinary Archipelago shop pattern.

        `create_as_hint` is 0, so nothing is hinted: no hint points are spent,
        nothing is broadcast, and no other player learns anything. It tells
        this client what it is being asked to buy and nothing else.
        """
        ids = [LOCATION_NAME_TO_ID[store_location_name(slot)]
               for slot in range(1, self.session.store_slots + 1)
               if store_location_name(slot) in LOCATION_NAME_TO_ID]
        if not ids:
            return
        async_start(self.send_msgs([{
            "cmd": "LocationScouts", "locations": ids, "create_as_hint": 0,
        }]), name="phase10-scout-store")

    def read_store_stock(self, locations: list[Any]) -> None:
        """Remember what a scout said, for the slots it was about.

        LocationInfo answers scouts this client did not necessarily send -- the
        server replies to hints too -- so anything that is not a store slot is
        left alone rather than guessed at.
        """
        wanted = {LOCATION_NAME_TO_ID[store_location_name(slot)]: slot
                  for slot in range(1, self.session.store_slots + 1)
                  if store_location_name(slot) in LOCATION_NAME_TO_ID}
        for item in locations:
            location = getattr(item, "location", None)
            if location not in wanted:
                continue
            self.store_stock[location] = {
                "name": self.item_names.lookup_in_slot(item.item, item.player),
                "receiver": self.player_names.get(item.player, f"Player {item.player}"),
                "mine": item.player == self.slot,
                "progression": bool(item.flags & 0b001),
            }

    def sync_items(self) -> None:
        """Re-tally received items.

        Archipelago resends the full list, so this is a wholesale replace rather
        than an increment -- which also makes it safe to call on reconnect.
        """
        names = [
            self.item_names.lookup_in_game(item.item, self.game)
            for item in self.items_received
        ]
        before = self.session.unlocked_phases
        self.session.set_items(names)
        for phase in sorted(self.session.unlocked_phases - before):
            logger.info(f"Phase {phase} unlocked: {phase_description(phase)}")

    def restore_from(self, keys: dict[str, Any]) -> None:
        """Load a scorecard out of Data Storage, if there is one."""
        if self.save_key not in keys:
            return
        payload = keys[self.save_key]
        if self.session.load_payload(payload):
            game = self.session.game
            logger.info(
                f"Restored {len(game.rounds)} round(s), {game.total_score} points."
            )
        elif payload is not None:
            logger.info("Stored scorecard could not be read; starting a fresh one.")
        self.restore_state = "done"

    def on_deathlink(self, data: dict[str, Any]) -> None:
        super().on_deathlink(data)
        # The browser has the same guard. The tag is what asks for deaths,
        # but it can lag a slot switch, and a slot with DeathLink off must
        # never lose a hand to one.
        if not self.session.death_link:
            return
        hand = self.session.kill_hand()
        if hand is None:
            logger.info("DeathLink: no hand in progress, so nothing to lose.")
            return
        # send_death=False: settling this hand must not bounce a death back at
        # the player who killed us.
        self.settle(hand, send_death=False)

    def settle(self, hand, quiet: bool = False, send_death: bool = True) -> None:
        """Finish a hand and queue whatever checks it earned."""
        # Read before finish_hand, which takes the hand off the game.
        lost_to = None
        if hand.events and hand.events[-1].kind == "hand_failed":
            lost_to = hand.events[-1].detail.get("opponent")
        self.report_table()
        self._report_final_table()
        new = self.session.finish_hand(hand)
        result = self.session.last_result
        if not quiet and lost_to:
            logger.info(f"{lost_to} went out -- your round ends here.")
        if not quiet and result is not None:
            logger.info(str(result))
        if new:
            self.pending_locations.extend(new)
        self.save_pending = True
        # DeathLink goes out by score, not by losing: every `score_threshold`
        # points of round score sends one. A hand an incoming death ended is
        # absorbed instead, or linked players could bounce deaths forever.
        s = self.session
        if s.death_link or s.score_traps:
            reached = s.score_mark_due(absorb=not send_death)
            if reached is not None and s.death_link:
                self.score_deaths_pending.append(reached)
            if s.last_score_trap and not quiet:
                logger.info(f"Your score passed {reached}: {s.last_score_trap} "
                            f"will hit your next hand.")

    def report_table(self) -> None:
        """Read out what the seats did since anybody last looked.

        Drained rather than replayed, so nothing is printed twice.
        """
        table = self.session.table
        if table is None:
            return
        for who, what in table.drain_log():
            logger.info(f"{who} {what}")

    def _report_final_table(self) -> None:
        """What every seat had down, before the table is replaced.

        The /table command shows this until the next round starts, and the
        round ends the instant somebody goes out -- which is exactly when you
        want to look at it.
        """
        for seat in self.session.seats:
            groups = "  +  ".join(describe_meld(m) for m in seat.melds) or "nothing down"
            held = "went out" if seat.went_out else f"held {len(seat.hand)}"
            logger.info(f"  {seat.name} ({held}): {groups}")

    async def phase10_loop(self) -> None:
        while not self.exit_event.is_set():
            connected = self.logged_in

            if connected and self.tags_pending:
                self.tags_pending = False
                await self.update_death_link(self.session.death_link)

            while connected and self.score_deaths_pending:
                reached = self.score_deaths_pending.pop(0)
                name = self.player_names.get(self.slot, "A player")
                await self.send_death(f"{name} reached {reached} points.")

            if connected and self.restore_state == "needed":
                self.restore_state = "requested"
                await self.send_msgs([{"cmd": "Get", "keys": [self.save_key]}])

            if connected and self.save_pending and self.restore_state == "done":
                self.save_pending = False
                await self.send_msgs([{
                    "cmd": "Set",
                    "key": self.save_key,
                    "default": {},
                    "want_reply": False,
                    "operations": [
                        {"operation": "replace", "value": self.session.to_payload()}
                    ],
                }, {
                    # The public half: what the other AP_10 players see.
                    "cmd": "Set",
                    "key": score_key(self.team, self.slot),
                    "default": {},
                    "want_reply": False,
                    "operations": [
                        {"operation": "replace", "value": self.session.score_record()}
                    ],
                }])

            if connected and self.pending_locations:
                queued, self.pending_locations = self.pending_locations, []
                await self.check_locations(queued)
            if connected and self.session.goal_met and not self.goal_sent:
                await self.send_msgs(
                    [{"cmd": "StatusUpdate", "status": ClientStatus.CLIENT_GOAL}]
                )
                self.finished_game = True
                self.goal_sent = True
                logger.info("Goal complete.")
            await asyncio.sleep(0.1)

    def make_gui(self):
        # Imported here, not at module scope: kivy must stay off the import
        # path for the headless tests and for anyone running without a display.
        from .game_manager import Phase10Manager

        return Phase10Manager


async def main(args) -> None:
    from CommonClient import gui_enabled

    ctx = Phase10Context(args.connect, args.password)
    ctx.auth = args.name
    ctx.server_task = asyncio.create_task(server_loop(ctx), name="server loop")
    ctx.client_loop = asyncio.create_task(ctx.phase10_loop(), name="phase10 loop")

    if gui_enabled:
        ctx.run_gui()
    ctx.run_cli()

    await ctx.exit_event.wait()
    await ctx.shutdown()
