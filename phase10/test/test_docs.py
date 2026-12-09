"""The player-facing guides say what the world actually is.

Prose drifts from the code with nothing failing; these pin the few facts a
player acts on directly. The README sits outside the package, so its checks
only run from a source checkout.
"""

import json
import pathlib
import re
import unittest

from ..data import GAME_NAME

PACKAGE = pathlib.Path(__file__).resolve().parent.parent
README = PACKAGE.parent / "README.md"


def manifest() -> dict:
    return json.loads((PACKAGE / "archipelago.json").read_text(encoding="utf-8"))


class TestSetupGuide(unittest.TestCase):
    def guide(self) -> str:
        return (PACKAGE / "docs" / "setup_en.md").read_text(encoding="utf-8")

    def test_names_the_real_version_floor(self) -> None:
        # The guide said 0.6.8 while the world loads on 0.6.7.
        found = re.search(r"Archipelago (\d+\.\d+\.\d+) or newer", self.guide())
        self.assertIsNotNone(found)
        self.assertEqual(found.group(1), manifest()["minimum_ap_version"])

    def test_names_only_options_that_exist(self) -> None:
        # It described an "Include Skips" option that the world never had.
        try:
            from ..options import Phase10Options
        except ModuleNotFoundError:
            self.skipTest("the options need an Archipelago checkout")
        import typing
        names = {option.display_name for option in
                 typing.get_type_hints(Phase10Options).values()
                 if hasattr(option, "display_name")}
        for named in re.findall(r"^- \*\*(.+?)\*\*", self.guide(), re.M):
            self.assertIn(named, names)


@unittest.skipUnless(README.exists(), "README is not packaged")
class TestReadme(unittest.TestCase):
    def readme(self) -> str:
        return README.read_text(encoding="utf-8")

    def test_names_the_launcher_entry(self) -> None:
        # components.py registers "<GAME_NAME> Client"; the README said
        # "Phase 10 Client", which is not in the launcher.
        self.assertIn(f"**{GAME_NAME} Client**", self.readme())

    def test_every_options_row_is_whole(self) -> None:
        # The opponent_skill row was cut off after its first cell.
        for line in self.readme().splitlines():
            if line.startswith("| `"):
                self.assertGreaterEqual(line.count("|"), 4, line)
