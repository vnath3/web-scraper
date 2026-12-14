import unittest
from collections import defaultdict
from pathlib import Path

from leadgen.config_loader import load_config

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


class ZoneConfigTests(unittest.TestCase):
    def test_zoned_configs_do_not_overlap(self):
        seen = defaultdict(dict)
        zoned = 0
        for path in sorted(CONFIG_DIR.glob("sources*.yaml")):
            config = load_config(path)
            if config.zone is None:
                continue
            zoned += 1
            self.assertTrue(path.stem.endswith(f"_{config.zone}"), path.name)
            areas = seen[(config.category, config.location)]
            for sub_area in config.sub_areas:
                key = sub_area.casefold()
                self.assertNotIn(key, areas, f"{sub_area}: {path.name} and {areas.get(key)}")
                areas[key] = path.name
        self.assertGreater(zoned, 0)


if __name__ == "__main__":
    unittest.main()
