"""Dates, salary, requirements and summary parsing; title and location filters."""
import unittest
from zoneinfo import ZoneInfo

from jobnoti import dates
from jobnoti.ats.common import find_job_posting, jsonld_salary
from jobnoti.config import load_config
from jobnoti.extract import SkillMatcher, clearance, degree, make_salary, requirements, salary_from_text, years_required
from jobnoti.filters import TitleFilter
from jobnoti.textutil import html_to_text, summarize

from helpers import fixture, fixture_json

TZ = ZoneInfo("America/New_York")
NOW = dates.to_datetime("2026-11-30T20:00:00Z")
CFG = load_config("config.yaml")


class DatesTest(unittest.TestCase):
    def test_normalize(self):
        cases = {
            "2026-11-19T21:12:00-05:00": "2026-11-20T02:12:00Z",  # greenhouse first_published
            "2026-10-28T07:57:21.313+00:00": "2026-10-28T07:57:21Z",  # ashby publishedAt
            "2026-11-26T13:59:32.204Z": "2026-11-26T13:59:32Z",  # smartrecruiters releasedDate
            "2026-11-30T19:04:00+0000": "2026-11-30T19:04:00Z",  # jibe
            "2026-11-27": "2026-11-27",  # workable published_on, workday startDate: date only
            "2026-08-27T00:00:00.000+0000": "2026-08-27",  # midnight UTC = a bare date
            1794565648197: "2026-11-13T10:27:28Z",  # lever createdAt (ms)
            "Fri Nov 20 00:00:00 UTC 2026": "2026-11-20",  # successfactors datePosted meta
            "Mon, 30 Nov 2026 14:00:00 GMT": "2026-11-30T14:00:00Z",  # RSS pubDate
            "11/28/2026": "2026-11-28",
            "": None,
            "soon": None,
        }
        for raw, want in cases.items():
            self.assertEqual(dates.normalize(raw), want, raw)

    def test_workday_relative(self):
        today = NOW.date()
        self.assertEqual(dates.relative_days("Posted Today", today), "2026-11-30")
        self.assertEqual(dates.relative_days("Posted Yesterday", today), "2026-11-29")
        self.assertEqual(dates.relative_days("Posted 3 Days Ago", today), "2026-11-27")
        self.assertEqual(dates.posted_days_ago("Posted 30+ Days Ago"), 31)
        self.assertIsNone(dates.relative_days("", today))

    def test_format_posted(self):
        f = lambda v: dates.format_posted(v, NOW, TZ, "ET")  # noqa: E731
        self.assertEqual(f("2026-11-28T14:14:00Z"), "Nov 28, 2026 9:14 AM ET · 2 days ago")
        self.assertEqual(f("2026-11-30T19:30:00Z"), "Nov 30, 2026 2:30 PM ET · 30 minutes ago")
        self.assertEqual(f("2026-11-30T15:00:00Z"), "Nov 30, 2026 10:00 AM ET · 5 hours ago")
        self.assertEqual(f("2026-11-30T19:59:30Z"), "Nov 30, 2026 2:59 PM ET · 1 minute ago")
        self.assertEqual(f("2026-11-28"), "Nov 28, 2026 · 2 days ago")  # date only: no time shown
        self.assertEqual(f("2026-11-30"), "Nov 30, 2026 · today")
        self.assertEqual(f("2026-11-29"), "Nov 29, 2026 · 1 day ago")
        self.assertEqual(f("2026-11-20T05:00:00Z"), "Nov 20, 2026 · 10 days ago")  # local midnight = a date
        self.assertEqual(f("2026-07-01T16:00:00Z"), "Jul 1, 2026 12:00 PM ET · 152 days ago")  # EDT

    def test_age(self):
        self.assertAlmostEqual(dates.age_days("2026-11-16T20:00:00Z", NOW), 14.0)
        self.assertIsNone(dates.age_days(None, NOW))


class SalaryTest(unittest.TestCase):
    def test_format(self):
        f = lambda *a: make_salary(*a).text()  # noqa: E731
        self.assertEqual(f(120000, 150000, "USD", "year"), "$120k–$150k/yr")
        self.assertEqual(f(120000, 150000), "$120k–$150k/yr")
        self.assertEqual(f(55, 55, "USD", "per-hour-wage"), "$55/hr")
        self.assertEqual(f(45, 60.5), "$45–$60.50/hr")
        self.assertEqual(f(87069, 124385, "USD"), "$87.1k–$124.4k/yr")
        self.assertEqual(f(60000, 80000, "EUR", "1 YEAR"), "€60k–€80k/yr")
        self.assertEqual(f(100000, 120000, "CHF"), "CHF 100k–CHF 120k/yr")
        self.assertIsNone(make_salary(None, None))
        self.assertIsNone(make_salary(0, 0))

    def test_annual_usd(self):
        self.assertEqual(make_salary(50, 60).annual_usd(), (104000, 124800))  # hourly x 2080
        self.assertEqual(make_salary(10000, 10000, "USD", "month").annual_usd(), (120000, 120000))
        self.assertIsNone(make_salary(60000, 80000, "EUR").annual_usd())  # no guessed exchange rates

    def test_from_text(self):
        cases = {
            "The base salary range for this role is $120,000 - $150,000 per year.": "$120k–$150k/yr",
            "Pay: $55/hr": "$55/hr",
            "Compensation: USD 140K–180K plus equity": "$140k–$180k/yr",
            "Hourly rate: $45.00 to $60.50 an hour": "$45–$60.50/hr",
            "The United States base range for this position is $87,069-$124,385 plus equity.": "$87.1k–$124.4k/yr",
            "Salary range CA$144,900 – CA$189,200": "CA$144.9k–CA$189.2k/yr",
            "Our customers saved $5 - $10 million last year.": None,
            "We raised $120M from top investors.": None,
            "Offices in 50 countries, 3 to 5 days in office": None,
            # Currency before the sign, currency after the figures, no sign at all after a pay label
            "Pay Range: USD $120,400.00 - USD $180,600.00/Yr.": "$120.4k–$180.6k/yr",
            "Compensation range: 95,000.00-140,000.00 USD Annual": "$95k–$140k/yr",
            "Hiring range: 115,000 - 145,000 USD": "$115k–$145k/yr",
            "Salary: 145k-175k": "$145k–$175k/yr",
            # A lone figure labelled as pay needs no unit
            "Annual Salary: $140,000.00": "$140k/yr",
            "compensation: $150k": "$150k/yr",
            # Several ranges or figures: one span from the lowest to the highest
            "The base pay ranges from $124,500/year in our lowest market up to $236,500/year in our highest":
                "$124.5k–$236.5k/yr",
            "Colorado: $110,400 - $165,600; California: $127,000 - $190,500": "$110.4k–$190.5k/yr",
            # Not base pay
            "$20,000 annual bonus": None,
            "We offer a sign-on bonus of $10,000 annually. Salary $120,000 per year": "$120k/yr",
            "Base salary $90,000 - $110,000. Up to $20,000 relocation stipend.": "$90k–$110k/yr",
            "Team of 50 - 100 engineers; pay is great": None,
            "Pay: 3-5 days onsite": None,
            "$4,000 a month stipend": None,
            # Monthly pay (interns) and currency codes in front of or after a dollar sign
            "Pay: $8,250 - $11,000 monthly": "$8,250–$11k/mo",
            "Rate: $9,000 a month": "$9,000/mo",
            "The salary range is CAD $120,000 - CAD $150,000": "CA$120k–CA$150k/yr",
            "Base pay $100,000 - $120,000 CAD": "CA$100k–CA$120k/yr",
            "Salary: AUD $150,000 - $180,000": "A$150k–A$180k/yr",
        }
        for text, want in cases.items():
            got = salary_from_text(text)
            self.assertEqual(got.text() if got else None, want, text)

    def test_jsonld_salary(self):
        ld = {"baseSalary": {"@type": "MonetaryAmount", "currency": "USD",
                             "value": {"@type": "QuantitativeValue", "minValue": 120000, "maxValue": 150000, "unitText": "YEAR"}}}
        self.assertEqual(jsonld_salary(ld).text(), "$120k–$150k/yr")
        self.assertEqual(jsonld_salary({"baseSalary": {"currency": "USD", "value": {"value": 55, "unitText": "HOUR"}}}).text(), "$55/hr")
        self.assertIsNone(jsonld_salary({}))

    def test_find_job_posting(self):
        ld = find_job_posting(fixture("phenom_chewy_job.html"))  # 5 JSON-LD blocks, one JobPosting
        self.assertEqual(ld["@type"], "JobPosting")
        self.assertEqual(ld["title"], "Area Manager")


class RequirementsTest(unittest.TestCase):
    def test_years(self):
        cases = {
            "3+ years of experience with Python": (3, None),
            "5-7 years of professional experience": (5, 7),
            "at least five years of industry experience": (5, None),
            "Minimum of 2 years experience in a SOC": (2, None),
            "Requires 8 or more years of related experience": (8, None),
            "BS with 12+ years of experience or MS with 10 years": (10, None),  # alternatives: the lowest bar
            "We have been in business for 25 years and are 3 years old": None,
            "3+ yrs of experience with Python": (3, None),
            "Minimum 2 yrs experience": (2, None),
            "3-5 yrs exp. in Java": (3, 5),
            "10+ years of industry experience (preferred); 3+ years required": (3, None),
            "5+ years of experience in software, 2+ years with AWS": (5, None),  # no "or": the first one
            "Ideally 7+ years of experience leading teams": None,
            "7+ years of experience is a plus": None,
        }
        for text, want in cases.items():
            self.assertEqual(years_required(text), want, text)

    def test_years_skip_preferred_section(self):
        skills = SkillMatcher([])
        html = ("<h3>Basic Qualifications</h3><ul><li>2+ years of experience with Python</li></ul>"
                "<h3>Preferred Qualifications</h3><ul><li>8+ years of experience with distributed systems</li></ul>")
        self.assertEqual(requirements(html, skills).years, (2, None))
        only_preferred = "<h3>Nice to have</h3><ul><li>5+ years of experience in fintech</li></ul><p>Python</p>"
        self.assertIsNone(requirements(only_preferred, skills).years)

    def test_degree(self):
        self.assertEqual(degree("Bachelor's degree in Computer Science or related field"), "BS in CS")
        self.assertEqual(degree("Bachelor’s or Master’s degree in Electrical Engineering"), "BS/MS in EE")
        self.assertEqual(degree("BS in Information Technology"), "BS in IT")
        self.assertEqual(degree("PhD in machine learning"), "PhD")
        self.assertEqual(degree("Associate's degree, or a Bachelor's degree in Cybersecurity"), "BS in Cybersecurity")
        self.assertIsNone(degree("No degree required"))

    def test_clearance(self):
        self.assertEqual(clearance("Active TS/SCI with Full Scope Polygraph required"), "TS/SCI w/ Poly")
        self.assertEqual(clearance("Must hold an active TS/SCI clearance"), "TS/SCI")
        self.assertEqual(clearance("Top Secret clearance required"), "Top Secret")
        self.assertEqual(clearance("Active Secret clearance required"), "Secret clearance")
        self.assertEqual(clearance("ability to obtain a Public Trust"), "Public Trust")
        self.assertIsNone(clearance("Store secrets in AWS Secrets Manager"))
        self.assertIsNone(clearance("The secret to our success is our people"))

    def test_skills(self):
        sk = SkillMatcher(CFG["skills"])
        text = "Python and AWS required. Python, Go, C++ and Kubernetes. Security+ or CISSP. Go above and beyond."
        self.assertEqual(sk.find(text, 4), ["Python", "AWS", "Go", "C++"])
        self.assertNotIn("Go", sk.find("Go above and beyond for customers", 4))
        self.assertIn("Security+", sk.find("CompTIA Security+ certification", 4))
        self.assertNotIn("SQL", sk.find("PostgreSQL experience", 4))

    def test_requirements_line(self):
        sk = SkillMatcher(CFG["skills"])
        desc = """<h2>About Us</h2><p>Founded in 1990, we have 3 offices and 25 years of history.</p>
        <h3>Basic Qualifications</h3><ul><li>3+ years of experience building APIs in Python on AWS</li>
        <li>Bachelor's degree in Computer Science</li><li>Active Secret clearance</li></ul>
        <h3>Benefits</h3><p>401(k), medical, dental</p>"""
        r = requirements(desc, sk)
        self.assertEqual(r.line(), "3+ yrs · Python, AWS · BS in CS · Secret clearance")
        self.assertEqual((r.min_years, r.clearance), (3, "Secret clearance"))

    def test_requirements_max_length(self):
        sk = SkillMatcher(CFG["skills"])
        desc = "<p>10+ years of experience. Python Java JavaScript TypeScript Kubernetes Terraform. Bachelor's or Master's degree in Computer Science. TS/SCI with polygraph.</p>"
        line = requirements(desc, sk).line(max_len=60)
        self.assertLessEqual(len(line), 60)
        self.assertTrue(line.startswith("10+ yrs"))


class SummaryTest(unittest.TestCase):
    def test_skips_about_us_and_eeo(self):
        desc = """<h2>About Acme</h2><p>Acme is the world's leading widget company with offices in 40 countries.</p>
        <h2>About the role</h2><p>You will build and maintain cloud-based payment APIs for the card platform. You will also mentor.</p>
        <h2>Equal Opportunity</h2><p>Acme is an equal opportunity employer without regard to race.</p>"""
        self.assertEqual(summarize(desc, "Acme"), "You will build and maintain cloud-based payment APIs for the card platform.")

    def test_skips_company_intro_without_headings(self):
        desc = "<p>Peraton is a next-generation national security company that drives missions of consequence.</p><p>Peraton is seeking a Senior Software Engineer to join our team of qualified individuals.</p>"
        self.assertEqual(summarize(desc, "Peraton"), "Peraton is seeking a Senior Software Engineer to join our team of qualified individuals.")

    def test_skips_labels_questions_greetings(self):
        desc = "<p><b>Req ID:</b> 78955</p><p><b>Location:</b> Tulsa</p><p>Are you passionate about data and believe it fuels us?</p><p>Hey, g'day, mabuhay, kia ora, hallo, vítejte!</p><p>The Data Architect designs the enterprise data platform for lending.</p>"
        self.assertEqual(summarize(desc, "BOK Financial"), "The Data Architect designs the enterprise data platform for lending.")

    def test_truncates_to_200(self):
        s = summarize("<p>" + "Design and operate large distributed systems " * 10 + ".</p>")
        self.assertLessEqual(len(s), 200)
        self.assertTrue(s.endswith("…"))

    def test_entity_escaped_html(self):
        gh = fixture_json("greenhouse_discord_detail.json")["content"]  # "&lt;div ..."
        self.assertNotIn("&lt;", html_to_text(gh))
        self.assertTrue(summarize(gh, "Discord"))


class FilterTest(unittest.TestCase):
    def setUp(self):
        self.t = TitleFilter(CFG["categories"], CFG["title_exclude"])

    def test_categories(self):
        cases = {
            "Software Engineer": "Software", "Senior Backend Engineer": "Software", "Full-Stack Developer": "Software",
            "iOS Engineer": "Software", "Site Reliability Engineer II": "Software", "DevOps Engineer": "Software",
            "Cloud Infrastructure Engineer": "Software", "Data Engineer": "Software", "Machine Learning Engineer": "Software",
            "Embedded Firmware Engineer": "Software", "SDET": "Software", "QA Automation Engineer": "Software",
            "Security Engineer": "Cybersecurity", "SOC Analyst II": "Cybersecurity", "DevSecOps Engineer": "Cybersecurity",
            "Application Security Engineer": "Cybersecurity", "Penetration Tester": "Cybersecurity", "Red Team Operator": "Cybersecurity",
            "Threat Intelligence Analyst": "Cybersecurity", "Vulnerability Management Analyst": "Cybersecurity",
            "Incident Response Lead": "Cybersecurity", "IAM Engineer": "Cybersecurity", "GRC Analyst": "Cybersecurity",
            "ISSO": "Cybersecurity", "ISSM - TS/SCI": "Cybersecurity", "Cyber Operator": "Cybersecurity",
            "IT Support Specialist": "IT", "Help Desk Technician": "IT", "Service Desk Analyst": "IT", "Systems Administrator": "IT",
            "Network Engineer": "IT", "Network Administrator": "IT", "Database Administrator": "IT", "DBA": "IT",
            "Desktop Support Technician": "IT", "M365 Administrator": "IT", "Active Directory Engineer": "IT", "Intune Engineer": "IT",
        }
        for title, want in cases.items():
            self.assertEqual(self.t.match(title), want, title)

    def test_excludes_and_non_matches(self):
        for title in ["Security Officer", "Security Guard - Night Shift", "Sales Engineer", "Technical Recruiter",
                      "Forensic Accountant", "Mechanical Engineer", "Electrical Engineer", "Registered Nurse",
                      "CDL Truck Driver", "Account Executive", "Product Manager", "SOC 2 Compliance Manager",
                      "Commit to excellence"]:
            self.assertIsNone(self.t.match(title), title)

    def test_exclude_keeps_ciso_and_device_drivers(self):
        self.assertEqual(self.t.match("Chief Information Security Officer"), "Cybersecurity")
        self.assertEqual(self.t.match("Linux Device Driver Engineer"), "Software")

    def test_title_in_several_categories(self):
        self.assertEqual(self.t.categories_of("Security Software Engineer"), ["Software", "Cybersecurity"])
        self.assertEqual(self.t.categories_of("Sales Engineer"), [])

if __name__ == "__main__":
    unittest.main()
