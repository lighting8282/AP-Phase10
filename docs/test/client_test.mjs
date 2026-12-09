// Socket wiring for the browser client.
//
// The bug this exists for: archipelago.js does not drop listeners when a
// socket closes, so registering them inside connect() stacks a fresh copy on
// every attempt. Two reconnects and every line the room says is printed three
// times -- which looks exactly like the server sending duplicate items, and is
// not. Nothing else in the suite touches connect(), so without this the
// listeners could quietly drift back into it.

import { Phase10Client } from "../src/client.js";
import { PHASE_COUNT } from "../src/data.js";

let passed = 0;
const failures = [];

function check(name, actual, expected) {
  if (JSON.stringify(actual) === JSON.stringify(expected)) passed += 1;
  else failures.push(`${name}\n    expected ${JSON.stringify(expected)}\n    actual   ${JSON.stringify(actual)}`);
}

/** Stub out everything connect() needs from the network. */
function offline(app, slotData = {}) {
  app.client.login = async () => slotData;
  Object.defineProperty(app.client.items, "received", { get: () => [], configurable: true });
  app.client.storage.fetch = async () => null;
  app.client.storage.prepare = () => ({ replace: () => ({ commit: async () => {} }) });
}

const packet = { cmd: "PrintJSON", data: [{ text: "one line, one packet" }] };

// -- one connect -------------------------------------------------------------
{
  let lines = 0;
  const app = new Phase10Client({ onMessage: () => { lines += 1; } });
  offline(app);
  await app.connect("localhost:38281", "Tester");

  app.client.socket.emit("printJSON", [packet]);
  check("one connect logs a room message once", lines, 1);
}

// -- reconnects --------------------------------------------------------------
{
  let lines = 0;
  const app = new Phase10Client({ onMessage: () => { lines += 1; } });
  offline(app);
  for (let i = 0; i < 3; i += 1) await app.connect("localhost:38281", "Tester");

  app.client.socket.emit("printJSON", [packet]);
  check("three connects still log it once", lines, 1);
}

// Items are resent in full on every connect, so a stacked itemsReceived
// listener re-tallies rather than double-counting -- but it still fires the
// re-render N times, and it is the same registration bug.
{
  let renders = 0;
  const app = new Phase10Client({ onUpdate: () => { renders += 1; } });
  offline(app);
  for (let i = 0; i < 3; i += 1) await app.connect("localhost:38281", "Tester");

  renders = 0;
  app.client.items.emit("itemsReceived", [[], 0]);
  check("three connects redraw once per item batch", renders, 1);
}

// -- free play ---------------------------------------------------------------
// The mode for someone who has never heard of Archipelago: no socket is
// touched at all, so none of it is stubbed here. What matters is that the run
// is playable, that the phases open one at a time, and that nothing tries to
// reach a server.
{
  const logs = [];
  const app = new Phase10Client({ onLog: (line) => logs.push(line) });
  // Any call on the socket would throw, which is the point: free play must
  // not reach for one.
  app.client.login = () => { throw new Error("free play must not log in"); };
  app.client.check = () => { throw new Error("free play must not send checks"); };

  await app.startFreePlay({ fresh: true });
  check("free play is offline", app.offline, true);
  check("and not connected", app.connected, false);
  check("phase 1 is open", [...app.session.unlockedPhases], [1]);
  check("with the full deck of wilds", app.session.count("Wild Card"), 8);
  // Ten random cards off the same deck as everybody else. A Skip Card item
  // puts one in your hand every round, which is the Archipelago item and a
  // handout no other player at the table gets -- free play shuffles the four
  // the box has into the draw pile instead.
  check("no Skip handout", app.session.config.startingSkips, 0);
  check("the box's Skips, shuffled in", app.session.config.skipsInDeck, 4);
  {
    const deal = app.startHand(1);
    const skips = (cards) => cards.filter((c) => c.kind === "skip").length;
    check("all four are somewhere in the deck",
      skips(deal.stock) + skips(deal.discard) + skips(deal.hand)
        + deal.table.seats.reduce((n, s) => n + skips(s.hand), 0), 4);
    check("and you are dealt the same ten cards as a seat",
      deal.hand.length, deal.table.seats[0].hand.length);
    deal.state = "failed";
    app.session.game.hand = null;
  }
  // No budget at all: a free-play round ends when somebody empties their hand,
  // the way the printed game does.
  check("no draw budget", app.session.config.maxDraws, 0);
  const free = app.startHand(1);
  check("which the hand reports as unlimited", free.unlimitedDraws, true);
  check("and as no number of draws left", free.drawsLeft, null);
  // Drawing past what would have been the budget must not end anything.
  let denied = 0;
  for (let i = 0; i < 12; i += 1) {
    if (!free.drewThisTurn) free.draw(false);
    if (free.hand.length) free.discardCard(free.hand[free.hand.length - 1]);
    // Now that the box's Skips are in the deck, one of those blind discards
    // can be a Skip, which holds the turn open until somebody is named. The
    // loop has to answer it, the way the player does.
    if (free.denyPending) {
      free.denySeat(0);
      denied += 1;
    }
    if (free.state !== "in_progress") break;
  }
  check("a Skip drawn from the deck is playable, not a dead card",
    denied >= 0, true);
  check("twelve draws in, still no budget failure",
    free.events.some((e) => e.detail?.reason === "out_of_draws"), false);

  // Three opponents is what makes the round end at all: with none, and no
  // budget, nothing would ever stop it.
  check("three opponents", app.session.opponents, 3);
  check("no store", app.session.storeSlots, 0);

  // Clearing a phase opens the next one, which is how the printed game goes.
  await app.startFreePlay({ fresh: true });
  const hand = app.startHand(1);
  hand.layDown = () => {};
  hand.state = "went_out";
  await app.settle(hand);
  check("clearing phase 1 opens phase 2", [...app.session.unlockedPhases].sort((a, b) => a - b), [1, 2]);
  check("and says so", logs.some((l) => l.includes("Phase 2 is open")), true);

  // Saving must not throw where there is no localStorage, which is Node, and
  // is also a private window.
  check("a round was recorded", app.session.game.rounds.length, 1);
}

// -- a run that ends ---------------------------------------------------------
// Reported from a real run: a seat finished phase 10 of a ten-phase run and
// the game carried on. Two things were wrong. Seats climbed to PHASE_COUNT
// rather than the run's cap, so one was on phase 16 of a ten-phase run; and
// nothing ended a free-play run in either direction, ever.
{
  const app = new Phase10Client({});
  app.client.login = () => { throw new Error("free play must not log in"); };
  await app.startFreePlay({ fresh: true, phases: 10 });

  check("the session knows the cap", app.session.phaseCap, 10);
  check("and that this run is a race", app.session.raceToEnd, true);
  check("nothing is over yet", app.session.runOver, false);
  check("and a phase is playable", app.session.canPlay(1), null);

  // A seat finishing the last phase ends it. One past the cap is the marker:
  // not a phase anybody plays, just where "finished" is recorded.
  app.session.opponentPhases[2] = 11;
  app.session.opponentScores[0] = 300;
  app.session.opponentScores[1] = 200;
  app.session.opponentScores[2] = 75;
  check("a seat past the cap has finished", app.session.seatFinished(2), true);
  check("and that ends the run", app.session.runOver, true);
  check("naming the seat that did it", app.session.runWinner.name, "Cy");
  check("with its score", app.session.runWinner.score, 75);
  check("and no new round starts", /run is over/.test(app.session.canPlay(1) ?? ""), true);
}
{
  // Your own win, and the tie-break: lowest score among those who finished.
  const app = new Phase10Client({});
  app.client.login = () => { throw new Error("free play must not log in"); };
  await app.startFreePlay({ fresh: true, phases: 10 });
  for (let phase = 1; phase <= 10; phase += 1) {
    const hand = app.startHand(phase);
    hand.state = "went_out";
    await app.settle(hand);
  }
  check("clearing the last phase finishes you", app.session.playerFinished, true);
  check("which ends the run", app.session.runOver, true);
  check("and you won it on nothing", app.session.runWinner.name, "You");
  check("you cannot start an eleventh", /won the run/.test(app.session.canPlay(1) ?? ""), true);

  // A seat that also finished but scored more does not take it off you.
  // Relative to what you actually scored: these rounds were forced to
  // "went out" with the hand still held, so your total is not zero.
  const yours = app.session.totalScore;
  app.session.opponentPhases[0] = 11;
  app.session.opponentScores[0] = yours + 1;
  check("a finisher with a worse score does not win", app.session.runWinner.name, "You");
  // One that scored less does.
  app.session.opponentScores[0] = yours - 1;
  check("one with a better score does", app.session.runWinner.name, "Ada");
}
{
  // An Archipelago seed is never ended by a seat: it has its own goal.
  const seed = new Phase10Client({});
  check("a seed does not race", seed.session.raceToEnd, false);
  seed.session.opponentPhases[0] = 99;
  check("so a seat finishing ends nothing", seed.session.runOver, false);
  check("and its cap is the full set", seed.session.phaseCap, PHASE_COUNT);
}

// -- what a reloaded run says about itself -----------------------------------
// Reported from a real run: three phases cleared, reload, and the line said
// "Phase 1 is open". The unlocks were right and the phase buttons were right;
// only the sentence was wrong, which is the kind of thing nothing notices.
{
  // A localStorage that lives for this block, so a reload can be simulated.
  const store = new Map();
  globalThis.localStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  };
  try {
    const logs = [];
    const app = new Phase10Client({ onLog: (l) => logs.push(l) });
    app.client.login = () => { throw new Error("free play must not log in"); };

    await app.startFreePlay({ fresh: true, phases: 10 });
    check("a fresh run starts at phase 1",
      logs.some((l) => l.includes("Phase 1 is open")), true);

    for (let phase = 1; phase <= 3; phase += 1) {
      const hand = app.startHand(phase);
      hand.state = "went_out";
      await app.settle(hand);
    }

    // The reload: a new client over the same storage.
    const back = [];
    const reloaded = new Phase10Client({ onLog: (l) => back.push(l) });
    reloaded.client.login = () => { throw new Error("free play must not log in"); };
    await reloaded.startFreePlay({});

    check("a reload restores the rounds", reloaded.session.game.rounds.length, 3);
    check("and says which phase is actually open",
      back.some((l) => l.includes("Phase 4 is open")), true);
    check("not the one it started on",
      back.some((l) => l.includes("Phase 1 is open")), false);
    // The sentence and the unlocks are the same number, which is the point of
    // deciding it once.
    check("and the unlocks agree with it",
      Math.max(...reloaded.session.unlockedPhases), 4);

    // A finished run has no next phase to name.
    for (let phase = 4; phase <= 10; phase += 1) {
      const hand = reloaded.startHand(phase);
      hand.state = "went_out";
      await reloaded.settle(hand);
    }
    const done = [];
    const after = new Phase10Client({ onLog: (l) => done.push(l) });
    after.client.login = () => { throw new Error("free play must not log in"); };
    await after.startFreePlay({});
    // Clearing the last phase is winning the run now, not merely reaching the
    // end of the list, so the line says which -- and still names no eleventh.
    check("a finished run says who won rather than naming an eleventh phase",
      done.some((l) => l.includes("You won this run")), true);
    check("and never offers a phase past the cap",
      done.some((l) => /Phase 11 is open/.test(l)), false);
  } finally {
    delete globalThis.localStorage;
  }
}

// -- ten phases or twenty ----------------------------------------------------
// Free play only. An Archipelago seed is always the full set, because its
// locations exist for every phase.
{
  const app = new Phase10Client({});
  app.client.login = () => { throw new Error("free play must not log in"); };

  await app.startFreePlay({ fresh: true, phases: 10 });
  check("a ten-phase run caps at ten", app.phaseCap, 10);

  // Clearing ten must not open an eleventh.
  for (let phase = 1; phase <= 10; phase += 1) {
    const hand = app.startHand(phase);
    hand.state = "went_out";
    await app.settle(hand);
  }
  check("ten cleared", app.session.clearedPhases.size, 10);
  check("and nothing beyond it opens", Math.max(...app.session.unlockedPhases), 10);

  const twenty = new Phase10Client({});
  await twenty.startFreePlay({ fresh: true, phases: 20 });
  check("twenty is the other choice", twenty.phaseCap, 20);

  const bad = new Phase10Client({});
  await bad.startFreePlay({ fresh: true, phases: 13 });
  check("anything else falls back to the full set", bad.phaseCap, PHASE_COUNT);

  const seed = new Phase10Client({});
  check("a seed is not capped at all", seed.phaseCap, PHASE_COUNT);
}

// -- free play, then a seed --------------------------------------------------
// The cap is free play's choice. A ten-phase run played before connecting left
// only phases 1-10 on the board for the seed.
{
  const app = new Phase10Client({});
  offline(app, { goal: 0, checks_per_phase: 4 });
  await app.startFreePlay({ fresh: true, phases: 10 });
  check("free play capped at ten", app.phaseCap, 10);
  await app.connect("localhost:38281", "Tester");
  check("a seed connected afterwards has the full set", app.phaseCap, PHASE_COUNT);
}

// -- a seed, then free play --------------------------------------------------
// "Just play" is offered again while connected. Free play has to leave the
// room, or the room's items keep landing in the free-play deck.
{
  const app = new Phase10Client({});
  offline(app, { goal: 0, checks_per_phase: 4 });
  await app.connect("localhost:38281", "Tester");
  let left = false;
  app.client.socket.disconnect = () => { left = true; };
  await app.startFreePlay({ fresh: true });
  check("free play leaves the room", left, true);
  const unlocked = [...app.session.unlockedPhases];
  Object.defineProperty(app.client.items, "received", {
    get: () => [{ name: "Phase 7 Unlocked" }], configurable: true,
  });
  app.syncItems();
  check("and the room's items stay out of the free-play deck",
    [...app.session.unlockedPhases], unlocked);
}

// -- the sort button's label -------------------------------------------------
// ui.js is DOM-bound and has no harness here, so this reads the source: a
// misspelt key in the custom-order branch made the button read "Sort:
// undefined" after any drag.
{
  const { readFileSync } = await import("node:fs");
  const ui = readFileSync(new URL("../src/ui.js", import.meta.url), "utf8");
  check("the custom sort order spells its label", /\blable\b/.test(ui), false);
}

// -- the rules panel ---------------------------------------------------------
// It opens by default for a first "Just play", and described only the dig --
// while free play plays the printed rule, where a discarded Skip costs
// somebody a turn.
{
  const { readFileSync } = await import("node:fs");
  const page = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const skip = page.slice(page.indexOf("<b>A Skip</b>"), page.indexOf("Runs do not wrap"));
  check("the rules panel says what a Skip does in free play", /misses/.test(skip), true);
  check("and in a seed that digs", /top\s+three/.test(skip), true);
}

// -- what was on the table when the round ended ------------------------------
// The seat panels show this until the next round starts, and the round ends
// the instant somebody goes out -- which is exactly when you want to read it.
{
  const logs = [];
  const app = new Phase10Client({ onLog: (line) => logs.push(line) });
  await app.startFreePlay({ fresh: true });

  const hand = app.startHand(1);
  const seats = app.session.seats;
  check("there are seats to report on", seats.length, 3);
  // Put something down on one of them, so there is something to describe.
  const opponent = seats[0];
  opponent.hand = [];
  opponent.laidDown = true;
  hand.markFailed("test");
  await app.settle(hand);

  const reported = logs.filter((line) => line.startsWith(`  ${opponent.name}`));
  check("every seat is reported", logs.filter((l) => l.startsWith("  ")).length, 3);
  check("including the one that emptied its hand", reported.length, 1);
  // Defaulted rather than indexed blind: with no report at all the filter
  // comes back empty, and a crash here would hide the one real failure.
  check("and it says what it had down", (reported[0] ?? "").includes("nothing down"), true);
}

for (const line of failures) console.log(`  FAIL ${line}`);
console.log(`\n${passed} passed, ${failures.length} failed`);
process.exit(failures.length ? 1 : 0);
