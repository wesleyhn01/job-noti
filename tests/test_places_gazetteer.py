import unittest

from jobnoti.places import parse_place


class GazetteerPlaceTest(unittest.TestCase):
    def check(self, text, states, us):
        p = parse_place(text)
        self.assertEqual(sorted(p.states), sorted(states), text)
        self.assertIs(p.us, us, text)

    def test_codes_without_commas(self):
        self.check("Richmond VA", ["VA"], True)
        self.check("VA-Springfield", ["VA"], True)
        self.check("Springfield-VA", ["VA"], True)
        self.check("Bengaluru IN", [], False)

    def test_bare_us_places(self):
        self.check("Fairfax County", ["VA"], True)
        self.check("Reston HQ", ["VA"], True)
        self.check("Hybrid - Reston", ["VA"], True)
        self.check("Arlington", ["VA", "TX", "MA"], True)
        self.check("Washington", ["DC", "WA"], True)
        self.check("Washington, DC", ["DC"], True)
        self.check("Kansas City", ["MO", "KS"], True)
        self.check("Greater Seattle Area", ["WA"], True)
        self.check("Annapolis Junction", ["MD"], True)

    def test_abroad(self):
        self.check("London", [], False)
        self.check("Bengaluru", [], False)
        self.check("Cambridge, UK", [], False)
        self.check("Pune, Maharashtra", [], False)
        self.check("Toronto, ON", [], False)

    def test_shared_names(self):
        self.check("Vienna", ["VA", "NY", "IL", "IN"], None)  # VA profile matches; not proof of a US job
        self.check("Vienna, VA", ["VA"], True)
        self.check("Dublin, OH", ["OH"], True)


if __name__ == "__main__":
    unittest.main()
