import unittest

import followup


class SmokeTest(unittest.TestCase):
    def test_package_imports(self):
        self.assertEqual(followup.__version__, "0.0.0")
