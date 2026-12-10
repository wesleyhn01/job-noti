"""Locations, workplace detection, and profile filters."""
import os
import unittest

from jobnoti.config import load_config, mentions_for
from jobnoti.extract import Requirements, make_salary
from jobnoti.places import LocationTerm, detect_workplace, normalize_workplace, split_places
from jobnoti.profiles import ConfigError, Posting, Profile, parse_profiles

CATS = ["Software", "Cybersecurity", "IT"]


def places(loc):
    return [(sorted(p.states), p.us, p.remote) for p in split_places(loc)]


class PlacesTest(unittest.TestCase):
    def test_ambiguous_names(self):
        st = lambda loc: [(sorted(p.states), p.us) for p in split_places(loc)]  # noqa: E731
        self.assertEqual(st("Virginia Beach"), [(["VA"], True)])
        self.assertEqual(st("Tbilisi, Georgia"), [([], False)])  # the country
        self.assertEqual(st("Atlanta, Georgia"), [(["GA"], True)])
        self.assertEqual(st("Kansas City"), [(["KS", "MO"], True)])  # shared name: either state matches
        self.assertEqual(st("Kansas City, KS"), [(["KS"], True)])

    def test_us_formats(self):
        cases = {
            "McLean, VA": [(["VA"], True, False)],
            "Tulsa, OK, US, 74101": [(["OK"], True, False)],
            "US-VA-Reston": [(["VA"], True, False)],
            "Virginia, United States": [(["VA"], True, False)],
            "Washington, DC": [(["DC"], True, False)],
            "Seattle, Washington": [(["WA"], True, False)],
            "Albuquerque, New Mexico": [(["NM"], True, False)],  # not Mexico
            "West Virginia": [(["WV"], True, False)],  # not Virginia
            "Kansas City, MO": [(["MO"], True, False)],
            "San Francisco Bay Area": [(["CA"], True, False)],
            "Remote (U.S.)": [([], True, True)],
        }
        for loc, want in cases.items():
            self.assertEqual(places(loc), want, loc)

    def test_non_us_codes_that_look_like_states(self):
        self.assertEqual(places("Toronto, ON, CA"), [([], False, False)])  # CA = Canada here
        self.assertEqual(places("Chennai, TN, IN"), [([], False, False)])  # TN/IN = India here
        self.assertEqual(places("London, England, United Kingdom"), [([], False, False)])
        self.assertEqual(places("Bengaluru, KA, IN"), [([], False, False)])
        self.assertEqual(places("Tel Aviv, TA, IL"), [([], False, False)])
        self.assertEqual(places("Tbilisi, Georgia"), [([], False, False)])

    def test_us_city_named_like_a_country(self):
        # "City, ST" wins over a country name in the city, and a county before a state code that is
        # also a country code (IN, CO, IL, DE) keeps it a state
        cases = {"Mexico, MO": ["MO"], "Peru, IN": ["IN"], "Mexico, MO, US": ["MO"], "Indianapolis, Marion, IN": ["IN"],
                 "Denver, Denver County, CO": ["CO"], "Chicago, Cook County, IL": ["IL"], "Wilmington, New Castle, DE": ["DE"]}
        for loc, states in cases.items():
            self.assertEqual(places(loc), [(states, True, False)], loc)

    def test_multiple_and_unknown(self):
        self.assertEqual(places("San Francisco Bay Area or Remote (U.S.)"), [(["CA"], True, False), ([], True, True)])
        self.assertEqual(places("Bangalore, India; Remote US"), [([], False, False), ([], True, True)])
        self.assertEqual(split_places("2 Locations"), [])  # Workday listing: unknown until the detail
        self.assertEqual(split_places(""), [])

    def test_terms(self):
        va = split_places("Arlington, VA, US, 22202")[0]
        self.assertTrue(LocationTerm("VA").matches(va, False))
        self.assertTrue(LocationTerm("Virginia").matches(va, False))
        self.assertTrue(LocationTerm("US").matches(va, False))
        self.assertTrue(LocationTerm("Arlington").matches(va, False))
        self.assertFalse(LocationTerm("MD").matches(va, False))
        self.assertFalse(LocationTerm("Remote").matches(va, False))
        self.assertTrue(LocationTerm("Remote").matches(va, True))  # a remote job listed in Arlington
        india = split_places("Remote - India")[0]
        self.assertTrue(LocationTerm("Remote").matches(india, False))
        self.assertFalse(LocationTerm("Remote US").matches(india, False))
        self.assertTrue(LocationTerm("/arl.*va/").matches(va, False))


class WorkplaceTest(unittest.TestCase):
    def test_normalize(self):
        for raw, want in {"OnSite": "onsite", "On-site": "onsite", "Hybrid": "hybrid", "remote": "remote",
                          "remote_local": "remote", "In Office": "onsite", "": None, None: None}.items():
            self.assertEqual(normalize_workplace(raw), want, raw)

    def test_detect(self):
        self.assertEqual(detect_workplace("Software Engineer", "Remote (U.S.)"), "remote")
        self.assertEqual(detect_workplace("Software Engineer (Hybrid)", "Austin, TX"), "hybrid")
        self.assertEqual(detect_workplace("Remote Sensing Engineer", "Denver, CO"), None)
        self.assertEqual(detect_workplace("Engineer", "Denver, CO", "This role is hybrid, 3 days a week in the office."), "hybrid")
        self.assertEqual(detect_workplace("Engineer", "Denver, CO", "This position is fully remote."), "remote")
        self.assertEqual(detect_workplace("Engineer", "Denver, CO", "Candidates must work on-site in Denver."), "onsite")
        self.assertEqual(detect_workplace("Engineer", "Denver, CO", "We offer remote-friendly benefits."), None)


def post(**kw):
    base = dict(company="Capital One", sector="Financial Services", subsector="Banks", title="Software Engineer",
                categories={"Software"}, places=split_places("McLean, VA"), workplace="hybrid", final=True)
    base.update(kw)
    return Posting(**base)


def profile(**raw):
    return Profile.parse({"name": "p", **raw}, CATS, 0)


class ProfileTest(unittest.TestCase):
    def test_virginia_swe(self):
        p = profile(categories=["Software"], title_include=["software (engineer|developer)"], locations=["VA"])
        self.assertIsNone(p.reject(post()))
        self.assertEqual(p.reject(post(places=split_places("Austin, TX"))), "location")
        self.assertEqual(p.reject(post(title="Data Engineer")), "title")
        self.assertEqual(p.reject(post(categories={"Cybersecurity"})), "title")
        self.assertIsNone(p.reject(post(places=[])))  # unknown location kept by default
        self.assertEqual(profile(locations=["VA"], unknown_location="exclude").reject(post(places=[])), "location")
        self.assertIsNone(p.reject(post(places=split_places("Austin, TX; Reston, VA"))))  # any location counts

    def test_remote_terms(self):
        p = profile(locations=["VA", "Remote US"])
        self.assertIsNone(p.reject(post(places=split_places("Remote (U.S.)"), workplace="remote")))
        self.assertIsNone(p.reject(post(places=[], workplace="remote")))
        self.assertEqual(p.reject(post(places=split_places("Remote - India"), workplace="remote")), "location")

    def test_exclude_locations(self):
        p = profile(exclude_locations=["India"])
        self.assertEqual(p.reject(post(places=split_places("Bangalore, India"))), "location")
        self.assertIsNone(p.reject(post(places=split_places("Bangalore, India; Remote US"))))

    def test_workplace(self):
        p = profile(workplace=["remote", "hybrid"])
        self.assertIsNone(p.reject(post(workplace="hybrid")))
        self.assertEqual(p.reject(post(workplace="onsite")), "workplace")
        self.assertIsNone(p.reject(post(workplace=None)))
        self.assertEqual(profile(workplace=["remote"], unknown_workplace="exclude").reject(post(workplace=None)), "workplace")

    def test_salary(self):
        p = profile(min_salary="115k")
        self.assertIsNone(p.reject(post(salary=make_salary(100000, 130000))))  # mid 115k
        self.assertEqual(p.reject(post(salary=make_salary(60000, 120000))), "salary")  # mid 90k
        self.assertIsNone(p.reject(post(salary=make_salary(60, 70))))  # $60-70/hr = $135k/yr mid
        self.assertIsNone(p.reject(post(salary=None)))  # unknown kept by default
        self.assertIsNone(p.reject(post(salary=make_salary(1, 2), final=False)))  # not judged before the detail
        self.assertEqual(profile(min_salary=115000, unknown_salary="exclude").reject(post(salary=None)), "salary")
        self.assertEqual(profile(min_salary=115000, unknown_salary="exclude").reject(post(salary=make_salary(90000, 120000, "EUR"))), "salary")
        for cur in ("EUR", "CAD", "GBP"):  # never passes, also when unknown pay is kept (the default)
            self.assertEqual(p.reject(post(salary=make_salary(150000, 200000, cur))), "salary", cur)
        self.assertIsNone(profile(min_salary=115000, salary_basis="max").reject(post(salary=make_salary(60000, 120000))))
        self.assertEqual(profile(min_salary=115000, salary_basis="min").reject(post(salary=make_salary(100000, 130000))), "salary")

    def test_experience_and_clearance(self):
        p = profile(max_years=3, clearance="exclude")
        self.assertIsNone(p.reject(post(reqs=Requirements(years=(2, None)))))
        self.assertEqual(p.reject(post(reqs=Requirements(years=(5, None)))), "experience")
        self.assertEqual(p.reject(post(reqs=Requirements(clearance="TS/SCI"))), "clearance")
        self.assertIsNone(p.reject(post(reqs=Requirements(clearance="Public Trust"))))
        self.assertEqual(profile(clearance="only").reject(post(reqs=Requirements())), "clearance")

    def test_companies_and_sectors(self):
        self.assertIsNone(profile(companies=["capital"]).reject(post()))
        self.assertEqual(profile(companies=["booz"]).reject(post()), "company")
        self.assertEqual(profile(exclude_companies=["Capital One"]).reject(post()), "company")
        self.assertIsNone(profile(sectors=["financial services"]).reject(post()))
        self.assertEqual(profile(sectors=["Healthcare"]).reject(post()), "company")
        # whole words of the name, not any substring
        self.assertIsNone(profile(companies=["capital one"]).reject(post()))
        self.assertEqual(profile(companies=["capit"]).reject(post()), "company")
        self.assertEqual(profile(companies=["ge"]).reject(post(company="Edgewater Networks")), "company")
        self.assertIsNone(profile(companies=["ge"]).reject(post(company="GE Aerospace")))
        self.assertIsNone(profile(exclude_companies=["meta"]).reject(post(company="Metaverse Labs")))
        self.assertEqual(profile(exclude_companies=["meta"]).reject(post(company="Meta")), "company")
        self.assertEqual(profile(companies=["AT&T"]).reject(post(company="Capital One")), "company")
        self.assertIsNone(profile(companies=["AT&T"]).reject(post(company="AT&T Inc.")))


class ProfileConfigTest(unittest.TestCase):
    def test_typos_and_bad_values_are_explained(self):
        cases = [
            ({"locaton": ["VA"]}, "did you mean 'location'"),
            ({"categories": ["Cyber"]}, "unknown category 'Cyber'"),
            ({"workplace": ["garage"]}, "remote, hybrid, in-office"),
            ({"experience": ["wizard"]}, "intern, junior, associate"),
            ({"salary": 100000, "min_salary": 90000}, "not both"),
            ({"min_salary": "lots"}, "115k"),
            ({"clearance": "no"}, "any, exclude, only"),
            ({"title_include": ["("]}, "bad regex"),
        ]
        for raw, msg in cases:
            with self.assertRaises(ConfigError) as cm:
                profile(**raw)
            self.assertIn(msg, str(cm.exception))
        with self.assertRaises(ConfigError):
            parse_profiles({"profiles": [{"name": "a"}, {"name": "a"}]}, CATS)

    def test_defaults_and_mentions(self):
        self.assertEqual([p.name for p in parse_profiles(None, CATS)], ["All jobs"])
        os.environ["SWE_IDS"] = "111,222"
        try:
            ps = parse_profiles({"profiles": [{"name": "a", "mention": ["$SWE_IDS", "333"]}, {"name": "b"}]}, CATS)
        finally:
            del os.environ["SWE_IDS"]
        self.assertEqual(ps[0].mention, ["111", "222", "333"])
        self.assertEqual(mentions_for(ps, ["999"]), ["111", "222", "333", "999"])

    def test_repo_profiles_load(self):
        cfg = load_config("config.yaml", "profiles.yaml")
        self.assertTrue(cfg["profiles"])
        for p in cfg["profiles"]:
            self.assertTrue(p.describe(CATS).startswith(p.name))


if __name__ == "__main__":
    unittest.main()
