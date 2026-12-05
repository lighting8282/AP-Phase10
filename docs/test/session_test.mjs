// Replay the Python session's recorded behaviour against the JS port.
//
// The session decides which location IDs a finished hand is worth. Getting
// that wrong reports the wrong check, and nothing notices until a seed is half
// played -- so this compares against Python rather than against my own
// expectations of the port.
//
// Regenerate the fixtures with: python tools/export_session_fixtures.py

import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

import { Phase10Session, readScoreRecord, scoreKey } from "../src/session.js";
import { Phase10Game } from "../src/game.js";
import {
  AP_POINT, BUFF_SKIP, BUFF_WILD, LEAN_DEAL, WILD_THEFT, LOCATION_NAME_TO_ID, MULLIGAN, PHASE_COUNT,
  SKIP_CARD,
  SCORE_REDUCTION, SCORE_REDUCTION_VALUE, phaseUnlock, storeGate,
  storeLocationName, STORE_ALL_AT_ONCE, STORE_ALWAYS_OPEN, STORE_GATINGS, STORE_LADDER,
} from "../src/data.js";
import { isWild } from "../src/cards.js";

const here = dirname(fileURLToPath(import.meta.url));
const fixtures = JSON.parse(readFileSync(join(here, "session_fixtures.json"), "utf8"));

let passed = 0;
const failures = [];

function check(name, actual, expected) {
  const a = JSON.stringify(actual);
  const e = JSON.stringify(expected);
  if (a === e) {
    passed += 1;
  } else {
    failures.push(`${name}\n    expected ${e}\n    actual   ${a}`);
  }
}

function session(slot, items) {
  const s = Phase10Session.fromSlotData(slot, new Phase10Game({ seed: 0 }));
  s.setItems(items);
  return s;
}

// -- config derivation -------------------------------------------------------
for (const c of fixtures.config) {
  const s = session(
    { goal: 0, starting_draws: c.starting_draws, checks_per_phase: 4 },
    c.items,
  );
  const cfg = s.config;
  check(
    `config draws=${c.starting_draws} items=[${c.items.join(",")}]`,
    {
      handSize: cfg.handSize,
      wildsInDeck: cfg.wildsInDeck,
      maxDraws: cfg.maxDraws,
      startingSkips: cfg.startingSkips,
    },
    c.config,
  );
}

// -- earned tiers ------------------------------------------------------------
for (const t of fixtures.tiers) {
  const s = session(
    { goal: 0, starting_draws: t.budget, checks_per_phase: t.checks_per_phase },
    [phaseUnlock(3)],
  );
  const hand = s.startHand(3);
  hand.state = t.state;
  hand.usedWildsInLayout = t.wilds;
  hand.drawsUsed = t.draws;
  check(
    `tiers checks=${t.checks_per_phase} ${t.state} wilds=${t.wilds} draws=${t.draws}/${t.budget}`,
    s.earnedTiers(hand),
    t.tiers,
  );
}

// -- full settle sequences ---------------------------------------------------
fixtures.sequences.forEach((script, index) => {
  const items = [];
  for (let p = 1; p <= PHASE_COUNT; p += 1) items.push(phaseUnlock(p));
  items.push("Phase Lock");
  const s = session(
    { goal: script.goal, starting_draws: 8, checks_per_phase: 4 },
    items,
  );

  script.steps.forEach((step, stepIndex) => {
    const hand = s.startHand(step.phase);
    hand.state = step.state;
    hand.usedWildsInLayout = 1;
    hand.drawsUsed = 5;
    hand.hand = [];
    const ids = s.finishHand(hand).slice().sort((a, b) => a - b);
    const label = `seq${index} step${stepIndex} phase ${step.phase} ${step.state}`;
    check(`${label} ids`, ids, step.ids);
    check(`${label} handsWon`, s.handsWon, step.handsWon);
    check(`${label} lockedPhase`, s.lockedPhase, step.lockedPhase);
    check(`${label} goalMet`, s.goalMet, step.goalMet);
  });
});

// -- payload round trip ------------------------------------------------------
{
  const before = session({ goal: 0, starting_draws: 8, checks_per_phase: 4 },
    [phaseUnlock(2), phaseUnlock(7)]);
  for (const phase of [2, 7, 2]) {
    const hand = before.startHand(phase);
    hand.state = "phase_laid";
    hand.usedWildsInLayout = 0;
    hand.drawsUsed = 2;
    hand.hand = [];
    before.finishHand(hand);
  }
  const after = session({ goal: 0, starting_draws: 8, checks_per_phase: 4 }, []);
  check("payload restores", after.loadPayload(before.toPayload()), true);
  check("payload restores score", after.totalScore, before.totalScore);
  check("payload restores wins", after.handsWon, before.handsWon);
  check("payload restores cleared", [...after.clearedPhases].sort(), [...before.clearedPhases].sort());
  check("payload survives JSON", (() => {
    const fresh = session({ goal: 0, starting_draws: 8, checks_per_phase: 4 }, []);
    return fresh.loadPayload(JSON.parse(JSON.stringify(before.toPayload()))) && fresh.totalScore;
  })(), before.totalScore);
  check("checked locations are not stored", "checked_locations" in before.toPayload(), false);
}

// -- death link ---------------------------------------------------------------
{
  check("death link off by default", session({}, []).deathLink, false);
  check("death link read from slot data",
    session({ death_link: true }, []).deathLink, true);

  const s = session({ death_link: true }, [phaseUnlock(1)]);
  check("a death between rounds costs nothing", s.killHand(), null);

  const hand = s.startHand(1);
  const killed = s.killHand();
  check("a death fails the hand in progress", killed === hand, true);
  check("the killed hand is failed", hand.state, "failed");
  check("a killed hand awards nothing", s.finishHand(hand), []);
  check("a killed hand is still a round played", s.game.rounds.length, 1);
  check("a killed hand is not a win", s.handsWon, 0);

  const done = session({ death_link: true }, [phaseUnlock(2)]);
  const laid = done.startHand(2);
  laid.state = "phase_laid";
  check("a death cannot re-fail a finished hand", done.killHand(), null);
  check("the finished hand keeps its state", laid.state, "phase_laid");
}

// -- fillers -----------------------------------------------------------------
// Mirrors TestMulligan / TestScoreReduction on the Python side.
{
  const opened = (copies) => {
    const s = session({}, [...Array(copies).fill(MULLIGAN), phaseUnlock(1)]);
    s.startHand(1);
    return s;
  };

  const none = session({}, [phaseUnlock(1)]);
  none.startHand(1);
  check("no Mulligans without the item", none.mulligansLeft, 0);
  check("and it says so", none.canMulligan(), "No Mulligans left.");

  const one = opened(1);
  const before = one.hand.hand.map((c) => `${c.kind}${c.rank}${c.color}`);
  check("a Mulligan is available on an untouched deal", one.canMulligan(), null);
  const drawsBefore = one.hand.drawsLeft;
  one.useMulligan();
  const after = one.hand.hand.map((c) => `${c.kind}${c.rank}${c.color}`);
  check("the hand is replaced", after.join() !== before.join(), true);
  check("it costs no draw", one.hand.drawsLeft, drawsBefore);
  check("the deal is full", one.hand.hand.length, one.config.handSize);
  check("the discard is reset to one", one.hand.discard.length, 1);
  // The opponents hold cards off the same deck, so counting only what the
  // player can see loses thirty of them.
  const seated = one.seats.reduce((n, seat) => n + seat.hand.length, 0);
  check(
    "the deck is conserved",
    one.hand.hand.length + seated + one.hand.discard.length + one.hand.stock.length,
    96 + one.config.wildsInDeck,
  );
  check("and it is spent", one.mulligansLeft, 0);

  const drawn = opened(1);
  drawn.hand.draw();
  check(
    "refused after the first draw",
    drawn.canMulligan(),
    "A Mulligan only works before your first draw.",
  );
  let threw = false;
  try {
    drawn.useMulligan();
  } catch {
    threw = true;
  }
  check("using it anyway throws", threw, true);
  check("a refusal does not spend it", drawn.mulligansLeft, 1);

  const idle = session({}, [MULLIGAN]);
  check("refused between rounds", idle.canMulligan(), "No hand in progress.");

  // Persistence: the count has to survive a reconnect or it is free forever.
  const saved = opened(2);
  saved.useMulligan();
  saved.game.hand = null;
  const restored = session({}, [MULLIGAN, MULLIGAN]);
  check("the payload loads", restored.loadPayload(saved.toPayload()), true);
  check("spent Mulligans survive a reconnect", restored.mulligansLeft, 1);

  const legacy = saved.toPayload();
  delete legacy.mulligans_used;
  const old = session({}, [MULLIGAN, MULLIGAN]);
  check("a save from before Mulligans worked still loads", old.loadPayload(legacy), true);
  check("and restores as none spent", old.mulligansLeft, 2);
}

{
  // A lost round worth exactly 80: low number cards are five each.
  const scored = (points, reductions) => {
    const items = Array(reductions).fill(SCORE_REDUCTION);
    const s = session({}, [...items, phaseUnlock(1)]);
    const hand = s.startHand(1);
    hand.state = "failed";
    hand.hand = Array(points / 5).fill({ kind: "number", rank: 5, color: "red" });
    s.finishHand(hand);
    return s;
  };

  const plain = scored(80, 0);
  check("the round really is worth 80", plain.game.totalScore, 80);
  check("no reduction leaves it alone", plain.totalScore, 80);

  const cut = scored(80, 2);
  check("each copy takes off its value", cut.scoreReduction, 2 * SCORE_REDUCTION_VALUE);
  check("the reported score drops", cut.totalScore, 80 - 2 * SCORE_REDUCTION_VALUE);
  check("the scorecard keeps the real cost", cut.game.totalScore, 80);

  check("floored at zero", scored(10, 4).totalScore, 0);
}

// -- what the seats are caught holding ---------------------------------------
// The mirror of test_session.py's block of the same name. The numbers are the
// ones the Python suite pins, so a port that drifts here shows up as a
// different score rather than as a crash.
{
  const seated = (opponents) => {
    const s = Phase10Session.fromSlotData(
      { goal: 0, starting_draws: 4, checks_per_phase: 4, opponents },
      new Phase10Game({ seed: 0 }),
    );
    s.setItems([phaseUnlock(1)]);
    return s;
  };

  const s = seated(3);
  const hand = s.startHand(1);
  s.seats[0].hand = [
    { kind: "number", rank: 12, color: "red" },
    { kind: "number", rank: 5, color: "blue" },
  ];
  s.seats[1].hand = [];
  hand.markFailed("test");
  s.finishHand(hand);
  check("a seat scores what it is caught holding", s.opponentScores[0], 15);
  check("and going out scores nothing", s.opponentScores[1], 0);

  const run = seated(1);
  for (let i = 0; i < 2; i += 1) {
    const h = run.startHand(1);
    run.seats[0].hand = [{ kind: "number", rank: 3, color: "green" }];
    h.markFailed("test");
    run.finishHand(h);
  }
  check("seat scores accumulate across rounds", run.opponentScores, [10]);

  const fresh = seated(1);
  check("they survive a reconnect", fresh.loadPayload(run.toPayload()), true);
  check("with the same totals", fresh.opponentScores, run.opponentScores);

  const older = run.toPayload();
  delete older.opponent_scores;
  const legacy = seated(1);
  check("a save without them still loads", legacy.loadPayload(older), true);
  check("and starts them at zero", legacy.opponentScores, [0]);

  // The cap was hardcoded to 10 and stayed there when the phases went to 20.
  const top = seated(1);
  top._opponentPhases = [PHASE_COUNT - 1];
  const climbing = top.startHand(1);
  top.seats[0].laidDown = true;
  climbing.markFailed("test");
  top.finishHand(climbing);
  check("a seat below the last phase still climbs", top.opponentPhases, [PHASE_COUNT]);

  const capped = seated(1);
  capped._opponentPhases = [PHASE_COUNT];
  const last = capped.startHand(1);
  capped.seats[0].laidDown = true;
  last.markFailed("test");
  capped.finishHand(last);
  check("and stops at the last one", capped.opponentPhases, [PHASE_COUNT]);
}

// -- the store ---------------------------------------------------------------
// The mirror of TestStore in phase10/test/test_session.py. Two numbers: a slot
// opens at a gate on points received, and costs a price out of points unspent.
{
  const store = (slots, points, gating) => {
    const s = Phase10Session.fromSlotData(
      { goal: 0, starting_draws: 4, checks_per_phase: 4, store_slots: slots,
        ...(gating ? { store_gating: gating } : {}) },
      new Phase10Game({ seed: 0 }),
    );
    s.setItems(Array(points).fill(AP_POINT));
    return s;
  };
  const POINTS = 10;   // store_points(6): the ladder's 8 plus 2 slack

  check("no points buys nothing", store(6, 0).canBuy(1).includes("opens at 1"), true);

  // Guarded rather than chained: a buy that throws would take the whole suite
  // down and hide every check after it, which is the opposite of what a
  // failure should do.
  const one = store(6, 1);
  check("one point opens the first slot", one.canBuy(1), null);
  if (one.canBuy(1) === null) {
    check("buying returns its id", one.buySlot(1), LOCATION_NAME_TO_ID[storeLocationName(1)]);
    check("and spends the point", one.pointsLeft, 0);
  }

  const twice = store(6, 4);
  if (twice.canBuy(1) === null) twice.buySlot(1);
  check("a slot cannot be bought twice", (twice.canBuy(1) ?? "").includes("already bought"), true);

  // Spending does not close a slot the gate had already opened.
  const gated = store(6, storeGate(2));
  if (gated.canBuy(1) === null) gated.buySlot(1);
  check("the gate is on points received, not points left", gated.canBuy(2), null);

  // The invariant the ladder exists for, over every point count and order.
  const orders = [];
  const permute = (rest, acc) => {
    if (!rest.length) { orders.push(acc); return; }
    rest.forEach((v, i) => permute([...rest.slice(0, i), ...rest.slice(i + 1)], [...acc, v]));
  };
  permute([1, 2, 3, 4, 5, 6], []);
  // The gated shapes: all at once shares one gate across every slot, so it
  // has to cover the whole store, and this is what proves that it does.
  // Always open has no gate and its own invariants, below.
  for (const gating of [STORE_LADDER, STORE_ALL_AT_ONCE]) {
    let stranded = null;
    for (let points = 0; points <= POINTS && !stranded; points += 1) {
      for (const order of orders) {
        const s = store(6, points, gating);
        for (const slot of order) {
          const refusal = s.canBuy(slot);
          if (refusal === null) s.buySlot(slot);
          else if (refusal.includes("costs")) { stranded = `${points}: ${refusal}`; break; }
        }
        if (stranded) break;
      }
    }
    check(`an open slot is always affordable, in any order (${gating})`, stranded, null);
  }

  // All at once: nothing, then everything, and the last slot as open as the first.
  const opened = (s) => [1, 2, 3, 4, 5, 6].filter((slot) => s.canBuy(slot) === null);
  check("all at once: nothing at 5 points", opened(store(6, 5, STORE_ALL_AT_ONCE)), []);
  check("all at once: everything at 6", opened(store(6, 6, STORE_ALL_AT_ONCE)), [1, 2, 3, 4, 5, 6]);
  const chooser = store(6, 6, STORE_ALL_AT_ONCE);
  if (chooser.canBuy(6) === null) chooser.buySlot(6);
  check("all at once: the last slot can be bought first", chooser.pointsLeft, 5);
  check("and the first is still open after it", chooser.canBuy(1), null);
  check("all at once: every slot costs one",
    [1, 2, 3, 4, 5, 6, 7, 8].map((slot) => store(8, 0, STORE_ALL_AT_ONCE).storePrice(slot)),
    [1, 1, 1, 1, 1, 1, 1, 1]);
  check("all at once: the refusal names the one gate",
    (store(6, 4, STORE_ALL_AT_ONCE).canBuy(3) ?? "").includes("opens at 6"), true);
  check("the slot data word is read", store(6, 0, "all_at_once").storeGating, STORE_ALL_AT_ONCE);
  check("a seed from before the option is a ladder", store(6, 0).storeGating, STORE_LADDER);
  check("an unknown word is a ladder too", store(6, 0, "nonsense").storeGating, STORE_LADDER);

  // -- always open: mirrors the always-open tests in test_session.py ---------
  const openStore = (prices, points, raw) => {
    const s = Phase10Session.fromSlotData(
      { goal: 0, starting_draws: 4, checks_per_phase: 4, store_slots: prices.length,
        store_gating: STORE_ALWAYS_OPEN, store_prices: raw === undefined ? prices : raw },
      new Phase10Game({ seed: 0 }),
    );
    s.setItems(Array(points).fill(AP_POINT));
    return s;
  };
  const first = openStore([3, 1, 2, 1, 1, 3], 1);
  check("always open sells a one-point slot at one point", first.canBuy(2), null);
  check("and refuses a dearer one only for cost", (first.canBuy(1) ?? "").includes("costs 3"), true);
  check("always open reads its prices from slot data",
    [1, 2, 3].map((slot) => openStore([3, 1, 2], 0).storePrice(slot)), [3, 1, 2]);
  for (const bad of [null, "3,1", [1, 2], [0, 1, 1], [4, 1, 1], [1.5, 1, 1]]) {
    check(`bad prices charge the worst case (${JSON.stringify(bad)})`,
      [1, 2, 3].map((slot) => openStore([1, 1, 1], 0, bad).storePrice(slot)), [3, 3, 3]);
  }
  check("always open has no gate", openStore([3, 3], 0).storeGate(1), 0);
  check("the logic counts a slot reachable at one slot's worth",
    [1, 2, 3, 4].map((slot) => storeGate(slot, 4, STORE_ALWAYS_OPEN)), [3, 3, 3, 3]);

  // What the pool guarantees: with the worst case in hand -- three a slot,
  // which it carries as progression -- every slot buys in any order, for
  // every way fill could have priced a four-slot store.
  const four = [];
  const permuteFour = (rest, acc) => {
    if (!rest.length) { four.push(acc); return; }
    rest.forEach((v, i) => permuteFour([...rest.slice(0, i), ...rest.slice(i + 1)], [...acc, v]));
  };
  permuteFour([1, 2, 3, 4], []);
  let unsound = null;
  for (let code = 0; code < 81 && !unsound; code += 1) {
    const prices = [0, 1, 2, 3].map((i) => 1 + Math.floor(code / 3 ** i) % 3);
    for (const order of four) {
      const s = openStore(prices, 12);
      for (const slot of order) {
        const refusal = s.canBuy(slot);
        if (refusal !== null) { unsound = `${prices} ${order}: ${refusal}`; break; }
        s.buySlot(slot);
      }
      if (unsound) break;
    }
  }
  check("with the worst case in hand everything buys in any order", unsound, null);

  // A slot bought costs exactly what it releases from the reserve.
  let moved = null;
  for (let points = 0; points <= 20 && !moved; points += 1) {
    const s = openStore([3, 1, 2, 1, 3, 2], points);
    const budget = s.buffPointsLeft;
    for (const slot of [6, 2, 4, 1, 5, 3]) {
      if (s.canBuy(slot) === null) {
        s.buySlot(slot);
        if (s.buffPointsLeft !== budget) { moved = `${points} points, slot ${slot}`; break; }
      }
    }
  }
  check("buying a slot never touches the card budget", moved, null);
  const roomy = openStore([1, 1, 1, 1, 1, 1], 18);
  check("what the slots do not cost is spending money", [roomy.pointsReserved, roomy.buffPointsLeft], [6, 12]);

  const full = store(6, POINTS);
  for (const slot of [6, 5, 4, 3, 2, 1]) {
    if (full.canBuy(slot) === null) full.buySlot(slot);
  }
  check("a full purse buys every slot dearest-first", full.boughtSlots.size, 6);

  check("no store refuses", store(0, 10).canBuy(1), "This seed has no store.");
  check("a slot past the end refuses", (store(4, 10).canBuy(5) ?? "").includes("slots 1 to 4"), true);

  const saved = store(6, POINTS);
  if (saved.canBuy(1) === null) saved.buySlot(1);
  if (saved.canBuy(5) === null) saved.buySlot(5);
  const fresh = store(6, POINTS);
  check("purchases survive a reconnect", fresh.loadPayload(saved.toPayload()), true);
  check("with the same slots", [...fresh.boughtSlots].sort(), [1, 5]);
  check("and the same balance", fresh.pointsLeft, saved.pointsLeft);

  const older = saved.toPayload();
  delete older.bought_slots;
  const legacy = store(6, POINTS);
  check("a save without purchases still loads", legacy.loadPayload(older), true);
  check("with nothing bought", legacy.boughtSlots.size, 0);

  // -- the one-use cards ------------------------------------------------------
  // The other half of the store, and the half that could break a seed rather
  // than a round. Archipelago's logic reasons about points *received* and
  // cannot model one being spent, so a player who spent the store's own money
  // on cards would leave locations the seed was generated as reachable with no
  // way left to reach them. The store reserves what the unbought slots cost;
  // everything here is that reservation.
  const BUDGET = 8;              // DEFAULT_BUFF_POINTS in data.py
  const WITH_BUFFS = POINTS + BUDGET;
  const buying = (points = WITH_BUFFS, slots = 6) => {
    const s = store(slots, points);
    s.items.set(phaseUnlock(1), 1);
    s.startHand(1);
    return s;
  };

  const bought = buying();
  const heldBefore = bought.hand.hand.length;
  const card = bought.canBuyBuff(BUFF_WILD) === null ? bought.buyBuff(BUFF_WILD) : null;
  check("a one-use card lands in your hand", card !== null && isWild(card), true);
  check("and the hand is one card bigger", bought.hand.hand.length, heldBefore + 1);
  check("and the engine counted it", bought.hand.boughtCards, 1);
  check("and it cost no draw", bought.hand.drawsUsed, 0);

  // A Mulligan redeals the hand outright, so the card bought into it -- and
  // the points it cost -- went with it.
  const mull = buying();
  mull.items.set(MULLIGAN, 1);
  check("a Mulligan is open before buying", mull.canMulligan(), null);
  mull.buyBuff(BUFF_WILD);
  check("and refused once a card is bought",
    mull.canMulligan(), "A Mulligan only works before you buy a card.");
  let redealt = true;
  try { mull.hand.redeal(); } catch { redealt = false; }
  check("the engine refuses the redeal too", redealt, false);

  // Every point the ladder does not need, not just the buff budget: the slack
  // is spendable too, and deliberately. It existed so the last slot was not
  // hostage to where the final point landed, and the reservation now does that
  // job outright -- so held back on top of it, it would only be a point nobody
  // could ever use.
  const LADDER = 8;               // sum([1, 1, 1, 1, 2, 2])
  const again = buying();
  const spare = again.buffPointsLeft;
  check("everything the ladder does not need is spendable", spare, WITH_BUFFS - LADDER);
  let times = 0;
  while (again.canBuyBuff(BUFF_SKIP) === null) { again.buyBuff(BUFF_SKIP); times += 1; }
  check("a one-use card is rebuyable while the spare points last", times, spare);
  check("and then the budget is gone", again.buffPointsLeft, 0);

  // The whole point: every purse a default store can hold, spent down to the
  // last card the store will sell, then all 720 orders for the six slots.
  let strandedByBuff = null;
  for (let points = 0; points <= WITH_BUFFS && !strandedByBuff; points += 1) {
    const spent = buying(points);
    while (spent.canBuyBuff(BUFF_SKIP) === null) spent.buyBuff(BUFF_SKIP);
    const spentMap = new Map(spent.buffsBought);
    for (const order of orders) {
      const s = store(6, points);
      s.buffsBought = new Map(spentMap);
      for (const slot of order) {
        const refusal = s.canBuy(slot);
        if (refusal === null) s.buySlot(slot);
        else if (refusal.includes("costs")) {
          strandedByBuff = `${points} points, spent ${[...spentMap]}, ${order}: ${refusal}`;
          break;
        }
      }
      if (strandedByBuff) break;
    }
  }
  check("buying cards can never strand a slot, at any purse or order",
    strandedByBuff, null);

  // The dearest-first order is the one that strands the cheap slots, so it is
  // the one worth spending against.
  const drained = buying();
  while (drained.canBuyBuff(BUFF_WILD) === null) drained.buyBuff(BUFF_WILD);
  for (const slot of [6, 5, 4, 3, 2, 1]) {
    if (drained.canBuy(slot) === null) drained.buySlot(slot);
  }
  check("and a drained purse still buys every slot dearest-first",
    drained.boughtSlots.size, 6);

  const broke = buying(LADDER);   // exactly what the six slots cost, and no more
  check("the refusal says where the points went",
    (broke.canBuyBuff(BUFF_WILD) ?? "").includes("held for"), true);

  check("a card needs a hand to land in",
    (store(6, WITH_BUFFS).canBuyBuff(BUFF_WILD) ?? "").includes("start a round first"), true);

  const kept = buying();
  if (kept.canBuyBuff(BUFF_WILD) === null) kept.buyBuff(BUFF_WILD);
  const reloaded = store(6, WITH_BUFFS);
  check("cards bought survive a reconnect", reloaded.loadPayload(kept.toPayload()), true);
  check("with the same purchases", reloaded.buffsBought.get(BUFF_WILD), 1);
  check("and the same balance", reloaded.pointsLeft, kept.pointsLeft);

  const beforeBuffs = kept.toPayload();
  delete beforeBuffs.buffs_bought;
  const old = store(6, WITH_BUFFS);
  check("a save from before the cards existed still loads", old.loadPayload(beforeBuffs), true);
  check("with none bought", old.buffsBought.size, 0);
}

// -- the goal ----------------------------------------------------------------
// The mirror of TestGoal in phase10/test/test_session.py. The client and the
// world have to agree about what finishes a slot: a client that declares
// victory on a different count than the seed was generated for sends the goal
// early, and the server believes it.
{
  const goal = (slot) => Phase10Session.fromSlotData(
    { goal: 0, starting_draws: 4, checks_per_phase: 4, ...slot },
    new Phase10Game({ seed: 1 }),
  );
  const clearUpTo = (s, upto) => {
    for (let phase = 1; phase <= upto; phase += 1) {
      s.game.rounds.push({
        number: phase, phase, state: "went_out", score: 0,
        drawsUsed: 1, wildsUsed: 0, skipsPlayed: 0,
      });
    }
    return s;
  };

  // The bug this block exists for: ten was hardcoded when there were ten
  // phases and never moved when the other ten arrived, so a default seed --
  // whose own rule is HasAll(Phase 1..20 Clear) -- was won at half.
  check("ten of twenty is not the default goal", clearUpTo(goal({}), 10).goalMet, false);
  check("twenty of twenty is", clearUpTo(goal({}), 20).goalMet, true);

  check("phases_to_win 10 finishes at ten",
    clearUpTo(goal({ phases_to_win: 10 }), 10).goalMet, true);
  check("phases_to_win 14 does not finish at ten",
    clearUpTo(goal({ phases_to_win: 14 }), 10).goalMet, false);
  check("phases_to_win 14 finishes at fourteen",
    clearUpTo(goal({ phases_to_win: 14 }), 14).goalMet, true);

  // Named phases, not a count. Any ten standing in for the first ten is not
  // what HasAll(Phase 1..N Clear) says, and the seed is generated on that.
  const skipped = goal({ phases_to_win: 3 });
  for (const phase of [1, 2, 7]) {
    skipped.game.rounds.push({
      number: phase, phase, state: "went_out", score: 0,
      drawsUsed: 1, wildsUsed: 0, skipsPlayed: 0,
    });
  }
  check("three cleared is not the first three", skipped.goalMet, false);
  check("and the count alone would have said it was", skipped.clearedPhases.size, 3);

  // A seed from before the option carries no key, and its rule asked for all.
  const older = goal({});
  check("a seed without the key wants every phase", older.phasesToWin, PHASE_COUNT);

  check("phase_ten is untouched by any of it",
    clearUpTo(goal({ goal: 1, phases_to_win: 20 }), 10).goalMet, true);
}

// -- the skip mode -----------------------------------------------------------
// The mirror of TestSkipMode in phase10/test/test_session.py. The mode is a
// word, and it has to survive slot data intact: a seed generated for the dig
// whose client plays the deny is a seed whose measured clear rates describe a
// different game.
{
  const seed = (slot) => Phase10Session.fromSlotData(
    { goal: 0, starting_draws: 4, checks_per_phase: 4, ...slot },
    new Phase10Game({ seed: 2 }),
  );

  check("a seed digs unless it says otherwise", seed({}).skipMode, "dig");
  check("and its engine agrees", seed({}).config.skipMode, "dig");
  check("a seed can ask for the printed rule",
    seed({ skip_mode: "deny" }).skipMode, "deny");
  check("and its engine agrees too",
    seed({ skip_mode: "deny" }).config.skipMode, "deny");

  // Slot data arrives over the network. A word nobody recognises must land on
  // the measured mode rather than on the other one.
  for (const odd of ["DENY", "", "dug", null, 1]) {
    check(`${JSON.stringify(odd)} digs`, seed({ skip_mode: odd }).skipMode, "dig");
  }

  // How a Skip is obtained did not change with what it does.
  const dealt = seed({ skip_mode: "deny" });
  dealt.items.set(SKIP_CARD, 2);
  dealt.items.set(phaseUnlock(1), 1);
  check("the Skip is still dealt into your hand",
    dealt.startHand(1).skipsInHand, 2);
}

// -- DeathLink by score: mirrors TestScoreDeathLink in test_session.py ---------
{
  const linked = (score, every = 500) => {
    const s = Phase10Session.fromSlotData(
      { goal: 0, starting_draws: 6, checks_per_phase: 4, death_link: true, score_threshold: every },
      new Phase10Game({ seed: 0 }),
    );
    s.game.rounds.push({ number: 1, phase: 1, state: "failed", score,
      drawsUsed: 6, wildsUsed: 0, skipsPlayed: 0 });
    return s;
  };
  const crossed = linked(520);
  check("crossing the threshold sends one", crossed.scoreMarkDue(), 500);
  check("and not the same one twice", crossed.scoreMarkDue(), null);
  check("below it sends nothing", linked(499).scoreMarkDue(), null);
  const jump = linked(260, 100);
  check("a round that jumps two thresholds sends one", jump.scoreMarkDue(), 200);
  check("and the next is the one after", [jump.scoreMarkDue(), jump.nextScoreMark], [null, 300]);
  const hit = linked(510);
  check("an incoming death is absorbed, not returned", hit.scoreMarkDue({ absorb: true }), null);
  check("and the absorbed threshold stays spent", [hit.scoreMarkDue(), hit.nextScoreMark], [null, 1000]);
  const reduced = linked(490);
  reduced.setItems([SCORE_REDUCTION]);
  check("Score Reduction pushes the next death away",
    [reduced.totalScore, reduced.scoreMarkDue(), reduced.nextScoreMark], [465, null, 500]);
  const sent = linked(520);
  sent.scoreMarkDue();
  const back = linked(0);
  check("the count survives a reload", back.loadPayload(sent.toPayload()), true);
  check("so nothing is resent", [back.scoreMarks, back.scoreMarkDue()], [1, null]);
  const old = linked(1240);
  const oldPayload = old.toPayload();
  delete oldPayload.score_marks;
  const upgraded = linked(0);
  check("an old save loads", upgraded.loadPayload(oldPayload), true);
  check("and is caught up rather than replayed", [upgraded.scoreMarks, upgraded.scoreMarkDue()], [2, null]);
  for (const [given, expected] of [[250, 250], [50, 100], [5000, 1000], ["x", 500]]) {
    const read = Phase10Session.fromSlotData({ score_threshold: given }, new Phase10Game({ seed: 0 }));
    check(`the setting is held to its range (${given})`, read.scoreThreshold, expected);
  }
  check("absent is the default",
    Phase10Session.fromSlotData({}, new Phase10Game({ seed: 0 })).scoreThreshold, 500);
}

// -- score traps and going-out card points: mirror test_session.py ------------
{
  const fresh = (slot = {}) => Phase10Session.fromSlotData(
    { goal: 0, starting_draws: 6, checks_per_phase: 4, ...slot }, new Phase10Game({ seed: 0 }));
  const addRounds = (s, scores, wentOut = 0) => {
    for (const score of scores) {
      s.game.rounds.push({ number: s.game.rounds.length + 1, phase: 1, state: "failed",
        score, drawsUsed: 6, wildsUsed: 0, skipsPlayed: 0 });
    }
    for (let i = 0; i < wentOut; i += 1) {
      s.game.rounds.push({ number: s.game.rounds.length + 1, phase: 1, state: "went_out",
        score: 0, drawsUsed: 6, wildsUsed: 0, skipsPlayed: 0 });
    }
    return s;
  };

  const turns = fresh({ score_traps: true, score_threshold: 100 });
  const seen = [];
  for (let i = 0; i < 4; i += 1) {
    addRounds(turns, [100]);
    turns.scoreMarkDue();
    seen.push(turns.lastScoreTrap);
  }
  check("score traps take turns", seen, [LEAN_DEAL, WILD_THEFT, LEAN_DEAL, WILD_THEFT]);
  check("and count as pending traps", [turns.pending(LEAN_DEAL), turns.pending(WILD_THEFT)], [2, 2]);

  const added = fresh({ score_traps: true, score_threshold: 100 });
  added.setItems([LEAN_DEAL]);
  addRounds(added, [100]);
  added.scoreMarkDue();
  check("a score trap adds to traps received", added.pending(LEAN_DEAL), 2);

  const off = addRounds(fresh({ score_threshold: 100 }), [300]);
  off.scoreMarkDue();
  check("score traps off means none", [off.lastScoreTrap, off.pending(LEAN_DEAL)], [null, 0]);

  const absorbed = addRounds(fresh({ score_traps: true, score_threshold: 100 }), [150]);
  absorbed.scoreMarkDue({ absorb: true });
  check("an incoming death sets off no trap", [absorbed.lastScoreTrap, absorbed.scoreTrapsFired], [null, 0]);

  const saved = addRounds(fresh({ score_traps: true, score_threshold: 100 }), [250]);
  saved.scoreMarkDue();
  const restored = fresh({ score_traps: true, score_threshold: 100 });
  check("fired traps survive a reload", restored.loadPayload(saved.toPayload()), true);
  check("and are still pending", [restored.scoreTrapsFired, restored.pending(LEAN_DEAL)], [1, 1]);

  check("going out earns a card point each",
    addRounds(fresh({ store_slots: 6 }), [40, 5], 3).cardPointsEarned, 3);
  const budget = addRounds(fresh({ store_slots: 6 }), [], 2);
  budget.setItems(Array(3).fill(AP_POINT));
  check("earned points go to cards, not slots", [budget.pointsLeft, budget.buffPointsLeft], [3, 2]);

  // Exhaustive: buying cards never takes AP Points the unbought slots are owed.
  let stranded = null;
  for (let earned = 0; earned < 5 && !stranded; earned += 1) {
    for (let points = 0; points < 14 && !stranded; points += 1) {
      const s = addRounds(fresh({ store_slots: 6 }), [], earned);
      s.setItems([...Array(points).fill(AP_POINT), phaseUnlock(1)]);
      s.startHand(1);
      const floor = Math.min(s.pointsLeft, s.pointsReserved);
      for (let i = 0; i < 12; i += 1) {
        const buff = i % 2 ? BUFF_SKIP : BUFF_WILD;
        if (s.canBuyBuff(buff) === null) s.buyBuff(buff);
      }
      if (s.pointsLeft < floor) stranded = `${earned} earned, ${points} points`;
    }
  }
  check("buying cards never strands a slot", stranded, null);
}

// -- the public score: mirrors TestPublicScore ---------------------------------
{
  check("a record reads back, extra fields dropped",
    readScoreRecord({ score: 5, won: 1, cleared: 1, x: 9 }), { score: 5, won: 1, cleared: 1 });
  for (const bad of [null, [], "5", {}, { score: 5, won: 1 }, { score: -1, won: 0, cleared: 0 },
    { score: true, won: 0, cleared: 0 }, { score: "5", won: 0, cleared: 0 }]) {
    check(`a bad record is refused (${JSON.stringify(bad)})`, readScoreRecord(bad), null);
  }
  check("the key names team and slot", scoreKey(0, 3), "phase10_score_0_3");
  const mine = Phase10Session.fromSlotData({ goal: 0, starting_draws: 6, checks_per_phase: 4 },
    new Phase10Game({ seed: 0 }));
  mine.game.rounds.push({ number: 1, phase: 1, state: "failed", score: 40,
    drawsUsed: 6, wildsUsed: 0, skipsPlayed: 0 });
  check("the record is score, won and cleared", mine.scoreRecord(), { score: 40, won: 0, cleared: 0 });
}

// -- opponent_phase: mirrors TestOpponentPhase -------------------------------
{
  const table = (slot) => {
    const s = Phase10Session.fromSlotData(
      { goal: 0, starting_draws: 6, checks_per_phase: 4, opponents: 3, ...slot },
      new Phase10Game({ seed: 0 }));
    s.setItems(Array.from({ length: 20 }, (_, i) => phaseUnlock(i + 1)));
    return s;
  };
  const match = table({ opponent_phase: "match" });
  const seen = [];
  for (const phase of [1, 7, 18]) {
    match.startHand(phase);
    seen.push(match.seats.map((seat) => seat.phase));
    match.hand.markFailed("test");
    match.finishHand(match.hand);
  }
  check("matching seats play your phase", seen, [[1, 1, 1], [7, 7, 7], [18, 18, 18]]);
  match.startHand(5);
  for (const seat of match.seats) seat.laidDown = true;
  check("and do not climb", match.advanceOpponents(), []);

  const own = table({ opponent_phase: "own" });
  own.startHand(9);
  check("own seats start on phase 1", own.seats.map((seat) => seat.phase), [1, 1, 1]);
  for (const seat of own.seats) seat.laidDown = true;
  own.advanceOpponents();
  check("and climb their own", own.opponentPhases, [2, 2, 2]);

  check("a seed from before the option keeps its climb", table({}).opponentPhase, "own");
  check("an unknown word does too", table({ opponent_phase: "x" }).opponentPhase, "own");
}

// -- a won race survives a reload ---------------------------------------------
// A finished seat is saved one past the last phase. At a ten-phase cap that is
// 11 and loaded fine; at twenty it is 21, which the loader refused, so every
// seat went back to phase 1 and a run a seat had won reopened.
{
  const race = () => session(
    { goal: 0, starting_draws: 0, checks_per_phase: 0, race_to_end: true, opponents: 3 },
    [],
  );
  const won = race();
  won.opponentPhases[0] = PHASE_COUNT + 1;
  won._opponentScores = [50, 300, 300];
  check("a seat past the last phase ends the race", won.runOver, true);
  const back = race();
  check("the finished race loads",
    back.loadPayload(JSON.parse(JSON.stringify(won.toPayload()))), true);
  check("with the finished seat still finished", back.opponentPhases[0], PHASE_COUNT + 1);
  check("and the run still over", back.runOver, true);
}

for (const line of failures) console.log(`  FAIL ${line}`);
console.log(`\n${passed} passed, ${failures.length} failed`);
process.exit(failures.length ? 1 : 0);
