"""No order the client will sell the store in can strand the player.

The test that would have caught always_open. Its logic counted every slot
reachable at three points while the client sold them in any order, and nothing
that reasons from the access rules could see the difference -- fill, the
all-state sweep and `can_beat_game` all passed a seed where buying any one slot
first left 86 of 94 locations out of reach for good. This plays every order the
client permits on filled seeds and fails on the first that strands.

The options are the ones that stranded most: 4 checks a phase, where 8 of 20
always-open stores could not be finished at all.
"""

from Fill import distribute_items_restrictive

from .bases import Phase10TestBase
from .store_orders import stranding_order

#: Seeds per case. A stranding always-open store turned up in 143 of 180, so a
#: handful is plenty to catch a shape that strands, and the whole grid is
#: tools/check_store_balance.py's job.
SEEDS = range(1, 5)


class StoreOrderCase(Phase10TestBase):
    run_default_tests = False

    def test_no_purchase_order_strands(self) -> None:
        for seed in SEEDS:
            with self.subTest(seed=seed):
                self.world_setup(seed)
                distribute_items_restrictive(self.multiworld)
                self.assertIsNone(stranding_order(self.multiworld))


class TestTheDefaultStore(StoreOrderCase):
    options = {"checks_per_phase": 4, "store_slots": 6}


class TestAStoreThatAskedForAlwaysOpen(StoreOrderCase):
    """The seed the playtest found: 4 checks a phase, 4 slots, always_open."""
    options = {"checks_per_phase": 4, "store_slots": 4, "store_gating": "always_open"}


class TestATwoCheckStore(StoreOrderCase):
    options = {"checks_per_phase": 2, "store_slots": 6, "store_gating": "always_open"}
