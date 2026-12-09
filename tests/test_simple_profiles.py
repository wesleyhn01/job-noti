"""The simple profile keys (titles, salary, states/location, workplace, experience) and levels."""
import unittest

from test_profiles import CATS, post, profile

from jobnoti.extract import Requirements, make_salary
from jobnoti.levels import from_title, level_of, parse_levels
from jobnoti.places import split_places


class LevelTest(unittest.TestCase):
    def test_titles(self):
        cases = {
            "Software Engineering Intern, iOS (Summer 2027)": "intern",
            "Cybersecurity Co-op": "intern",
            "Junior Java Developer": "junior",
            "Software Engineer I": "junior",
            "Software Engineer 1 - Cloud": "junior",
            "New Grad Software Engineer": "junior",
            "Entry-Level IT Support Technician": "junior",
            "Associate Software Engineer": "associate",
            "Software Engineer II": "mid",
            "Mid-Level Python Developer": "mid",
            "Senior Software Engineer": "senior",
            "Sr. Cloud Engineer": "senior",
            "Software Engineer III": "senior",
            "Lead Data Engineer": "senior",
            "Senior Associate, Cyber": "senior",
            "Staff Software Engineer": "staff",
            "Principal Security Architect": "staff",
            "Engineering Manager, Payments": "manager",
            "Director of Information Security": "manager",
            "Associate Director, IT": "manager",
            "Software Engineer": None,
            "Member of Technical Staff, ML Platform": None,
            "Software Engineer in Test": None,
            "Partner Solutions Engineer": None,
        }
        for title, want in cases.items():
            self.assertEqual(from_title(title), want, title)

    def test_years_place_untitled_roles(self):
        self.assertEqual(level_of("Software Engineer", 0), "junior")
        self.assertEqual(level_of("Software Engineer", 2), "associate")
        self.assertEqual(level_of("Software Engineer", 3), "mid")
        self.assertEqual(level_of("Software Engineer", 6), "senior")
        self.assertEqual(level_of("Software Engineer", 10), "staff")
        self.assertEqual(level_of("Senior Software Engineer", 1), "senior")  # the title wins
        self.assertIsNone(level_of("Software Engineer", None))

    def test_profile_values(self):
        self.assertEqual(parse_levels(["intern", "junior", "associate"], "x"), {"intern", "junior", "associate"})
        self.assertEqual(parse_levels(["above"], "x"), {"mid", "senior", "staff", "manager"})
        self.assertEqual(parse_levels(["senior+"], "x"), {"senior", "staff", "manager"})
        self.assertEqual(parse_levels(["entry level", "new grad"], "x"), {"junior"})


class SimpleProfileTest(unittest.TestCase):
    def test_nothing_set_passes_everything(self):
        p = profile()
        for kw in ({}, {"salary": make_salary(60000, 60000, "USD", "year")}, {"places": split_places("London, UK")},
                   {"workplace": None}, {"level": "intern"}, {"level": "manager"}):
            self.assertIsNone(p.reject(post(**kw)), kw)

    def test_salary_unset_or_unknown_passes(self):
        p = profile(salary="100k")
        self.assertIsNone(p.reject(post(salary=None)))  # no pay listed: reported
        self.assertIsNone(p.reject(post(salary=make_salary(100000, 130000, "USD", "year"))))
        self.assertEqual(p.reject(post(salary=make_salary(60000, 70000, "USD", "year"))), "salary")

    def test_titles_categories_and_words(self):
        p = profile(titles=["Cybersecurity", "data engineer"])
        self.assertIsNone(p.reject(post(categories={"Cybersecurity"})))
        self.assertIsNone(p.reject(post(title="Senior Data Engineer", categories={"Software"})))
        self.assertEqual(p.reject(post(title="Backend Engineer", categories={"Software"})), "title")
        words_only = profile(titles=["Salesforce Administrator"])
        self.assertIsNone(words_only.reject(post(title="Salesforce Administrator II", categories=set())))
        self.assertEqual(words_only.reject(post(title="Software Engineer", categories={"Software"})), "title")

    def test_states_and_workplace_words(self):
        p = profile(states=["VA", "DC"], workplace=["hybrid", "in-office"])
        self.assertEqual(p.workplace, {"hybrid", "onsite"})
        self.assertIsNone(p.reject(post(places=split_places("Washington, DC"), workplace="onsite")))
        self.assertEqual(p.reject(post(workplace="remote")), "workplace")
        self.assertIsNone(p.reject(post(workplace=None)))  # not stated: passes
        self.assertEqual(p.reject(post(places=split_places("Austin, TX"))), "location")

    def test_experience(self):
        p = profile(experience=["intern", "junior", "associate"])
        self.assertIsNone(p.reject(post(level="junior")))
        self.assertIsNone(p.reject(post(level=None)))  # unknown: passes
        self.assertEqual(p.reject(post(level="senior")), "experience")
        self.assertEqual(p.reject(post(level="senior", final=False)), "experience")  # before the detail fetch too


if __name__ == "__main__":
    unittest.main()
