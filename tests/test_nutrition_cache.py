import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from budugu.nutrition_cache import lookup


class NutritionCacheTests(unittest.TestCase):
    def test_cache_survives_separate_open_and_explicit_refresh(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'cache.sqlite'
            fetch=Mock(side_effect=[{'matches':[1]},{'matches':[2]}])
            self.assertEqual(lookup(path,'Cooked rice',fetch),{'matches':[1]})
            self.assertEqual(lookup(path,' cooked  RICE ',fetch),{'matches':[1]})
            self.assertEqual(fetch.call_count,1)
            self.assertEqual(lookup(path,'cooked rice',fetch,refresh=True),{'matches':[2]})
            self.assertEqual(fetch.call_count,2)
