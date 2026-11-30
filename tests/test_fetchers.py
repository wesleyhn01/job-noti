"""Fetchers against recorded responses (tests/fixtures, recorded 2026-11-30 from the live endpoints)."""
import unittest

from jobnoti.ats import make_fetchers
from jobnoti.config import DEFAULTS
from jobnoti.http import Blocked, BoardGone, FetchError

from helpers import FakeHttp, fixture, fixture_json


def fetchers(routes, **cfg):
    http = FakeHttp(routes)
    return make_fetchers(http, {**DEFAULTS, **cfg}), http


class GreenhouseTest(unittest.TestCase):
    def test_listing(self):
        f, http = fetchers([("GET", r"boards-api\.greenhouse\.io/v1/boards/discord/jobs\?content=true&pay_transparency=true", fixture_json("greenhouse_discord.json"))])
        jobs = {j.id: j for j in f["greenhouse"].list_jobs("discord").jobs}
        self.assertEqual(len(jobs), 3)
        de = jobs["8942144002"]
        self.assertEqual(de.title, "Data Engineer")
        self.assertEqual(de.posted_at, "2026-11-26T01:13:44Z")  # first_published -05:00 -> UTC
        self.assertTrue(de.url.startswith("https://job-boards.greenhouse.io/discord/jobs/"))
        self.assertIn("<", de.description_html)  # entity-escaped content was decoded
        self.assertNotIn("&lt;", de.description_html)
        self.assertRegex(de.salary, r"^\$\d+k–\$\d+k/yr$")
        self.assertFalse(de.needs_detail)

    def test_404_is_gone(self):
        f, _ = fetchers([("GET", r"greenhouse", (404, {"status": 404, "error": "Job not found"}))])
        with self.assertRaises(BoardGone):
            f["greenhouse"].list_jobs("nope")

    def test_500_is_error_not_gone(self):
        f, http = fetchers([("GET", r"greenhouse", (500, "oops"))])
        with self.assertRaises(FetchError):
            f["greenhouse"].list_jobs("discord")
        self.assertEqual(len(http.fake.calls), http.retries + 1)  # retried with backoff


class LeverTest(unittest.TestCase):
    def test_listing_and_salary(self):
        f, _ = fetchers([("GET", r"api\.lever\.co/v0/postings/spotify\?mode=json&skip=0", (200, fixture_json("lever_spotify.json")))])
        jobs = f["lever"].list_jobs("spotify").jobs
        self.assertEqual(len(jobs), 2)
        acc = jobs[0]
        self.assertEqual(acc.salary, "$75.6k–$94.6k/yr")
        self.assertEqual(acc.posted_at, "2026-11-13T10:27:28Z")  # createdAt 1794565648197 ms
        self.assertIn("<h3>", acc.description_html)  # lists stitched in
        self.assertIsNone(jobs[1].salary)

    def test_document_not_found(self):
        f, _ = fetchers([("GET", r"lever", {"ok": False, "error": "Document not found"})])
        with self.assertRaises(BoardGone):
            f["lever"].list_jobs("nope")


class AshbyTest(unittest.TestCase):
    def test_listing_with_compensation(self):
        f, _ = fetchers([("GET", r"api\.ashbyhq\.com/posting-api/job-board/cognition\?includeCompensation=true", fixture_json("ashby_cognition.json"))])
        jobs = {j.title: j for j in f["ashby"].list_jobs("cognition").jobs}
        self.assertEqual(jobs["Applied AI Engineer"].salary, "$180k–$225k/yr")
        self.assertEqual(jobs["Network Engineer"].posted_at, "2026-09-16T00:16:06Z")
        self.assertIsNone(jobs["Network Engineer"].salary)


class SmartRecruitersTest(unittest.TestCase):
    def test_listing_then_detail(self):
        f, _ = fetchers([
            ("GET", r"/v1/companies/Canva/postings/6000000001610686$", fixture_json("smartrecruiters_canva_detail.json")),
            ("GET", r"/v1/companies/Canva/postings\?limit=100&offset=0", fixture_json("smartrecruiters_canva.json")),
        ])
        sr = f["smartrecruiters"]
        jobs = sr.list_jobs("Canva").jobs
        self.assertEqual([j.id for j in jobs], ["6000000001610686", "6000000001610681"])
        self.assertTrue(all(j.needs_detail for j in jobs))
        self.assertEqual(jobs[0].location, "London, England, United Kingdom")
        sr.detail("Canva", jobs[0])
        self.assertIn("Job Description", jobs[0].description_html)
        self.assertTrue(jobs[0].url.startswith("https://jobs.smartrecruiters.com/Canva/6000000001610686"))

    def test_empty_unknown_company_is_gone(self):
        f, _ = fetchers([
            ("GET", r"api\.smartrecruiters\.com", fixture_json("smartrecruiters_empty.json")),
            ("GET", r"careers\.smartrecruiters\.com/nonexistentxyz", (302, "", {"location": "https://www.smartrecruiters.com/"})),
        ])
        with self.assertRaises(BoardGone):
            f["smartrecruiters"].list_jobs("nonexistentxyz")


class WorkableTest(unittest.TestCase):
    def test_listing_synthetic_shape(self):
        f, _ = fetchers([("GET", r"apply\.workable\.com/api/v1/widget/accounts/example\?details=true", fixture_json("workable_SYNTHETIC.json"))])
        j = f["workable"].list_jobs("example").jobs[0]
        self.assertEqual((j.id, j.posted_at), ("A1B2C3D4E5", "2026-11-27"))
        self.assertEqual(j.location, "New York, New York, United States (Remote)")

    def test_ip_block_is_reported_without_retrying(self):
        f, http = fetchers([("GET", r"workable", (429, "Too many requests for resources that do not exist (404). Access is temporarily blocked."))])
        with self.assertRaises(Blocked):
            f["workable"].list_jobs("huggingface")
        self.assertEqual(len(http.fake.calls), 1)


class WorkdayTest(unittest.TestCase):
    def test_robots_sites(self):
        from jobnoti.ats.workday import parse_robots
        self.assertEqual(parse_robots(fixture("workday_rtx_robots.txt")), ["REC_RTX_Ext_Gateway", "Union_Workers_Career_Page"])

    def routes(self):
        return [
            ("GET", r"capitalone\.wd12\.myworkdayjobs\.com/robots\.txt", "Sitemap: https://capitalone.wd12.myworkdayjobs.com/Capital_One/siteMap.xml\n\nUser-agent: *\nAllow: /Capital_One/\nDisallow: /refreshFacet/"),
            ("POST", r"/wday/cxs/capitalone/Capital_One/jobs$", fixture_json("workday_capone_page0.json")),
            ("GET", r"/wday/cxs/capitalone/Capital_One/job/McLean-VA/", fixture_json("workday_capone_detail.json")),
        ]

    def test_listing_and_detail(self):
        f, http = fetchers(self.routes())
        wd = f["workday"]
        listing = wd.list_jobs("capitalone.wd12.myworkdayjobs.com", cutoff_days=14)
        self.assertTrue(listing.complete)
        jobs = {j.title: j for j in listing.jobs}
        fs = jobs["Full-stack Engineer 4, Shopping Tech (Remote - Eligible)"]
        self.assertEqual(fs.id, "/job/McLean-VA/Full-stack-Engineer-4--Shopping-Tech--Remote---Eligible-_R1006647-1")
        self.assertTrue(fs.needs_detail)
        wd.detail("capitalone.wd12.myworkdayjobs.com", fs)
        self.assertEqual(fs.posted_at, "2026-11-30")  # detail startDate: a bare date
        self.assertEqual(fs.location, "McLean, VA; US Remote")
        self.assertIn("Full-stack Engineer 4", fs.description_html)

    def test_early_stop_after_old_pages(self):
        def page(offset, posted):
            return {"total": 200, "jobPostings": [{"title": f"Software Engineer {offset + i}", "externalPath": f"/job/X/SE_{offset + i}",
                                                   "locationsText": "Remote", "postedOn": posted} for i in range(20)]}
        pages = [page(0, "Posted Today"), page(20, "Posted 9 Days Ago"), page(40, "Posted 30+ Days Ago"),
                 page(60, "Posted 30+ Days Ago"), page(80, "Posted 30+ Days Ago"), page(100, "Posted Today")]
        f, http = fetchers([("GET", r"robots\.txt", "User-agent: *\nAllow: /Site/"), ("POST", r"/jobs$", pages)], workday_early_stop_pages=3)
        listing = f["workday"].list_jobs("x.wd1.myworkdayjobs.com", cutoff_days=14)
        self.assertFalse(listing.complete)  # absent ids must not be read as closed
        self.assertEqual(len(listing.jobs), 100)
        self.assertEqual(sum(1 for m, _ in http.fake.calls if m == "POST"), 5)

    def test_unknown_tenant_is_gone(self):
        f, _ = fetchers([("GET", r"robots\.txt", (500, "error"))])
        with self.assertRaises(BoardGone):
            f["workday"].list_jobs("nope.wd5.myworkdayjobs.com")

    def test_cloudflare_challenge_is_blocked(self):
        f, http = fetchers([
            ("GET", r"robots\.txt", "User-agent: *\nAllow: /Site/"),
            ("POST", r"/jobs$", (403, "<html><title>Just a moment...</title></html>", {"cf-mitigated": "challenge", "content-type": "text/html"})),
        ])
        with self.assertRaises(Blocked):
            f["workday"].list_jobs("x.wd1.myworkdayjobs.com")
        self.assertEqual(sum(1 for m, _ in http.fake.calls if m == "POST"), 1)  # no pointless retries


class PhenomTest(unittest.TestCase):
    def test_listing_and_jsonld_detail(self):
        f, _ = fetchers([
            ("POST", r"careers\.chewy\.com/widgets", fixture_json("phenom_chewy.json")),
            ("GET", r"careers\.chewy\.com/us/en/job/", fixture("phenom_chewy_job.html")),
        ])
        ph = f["phenom"]
        jobs = {j.title: j for j in ph.list_jobs("careers.chewy.com").jobs}
        swe = jobs["Software Engineer II"]
        self.assertEqual(swe.posted_at, "2026-11-02")
        self.assertEqual(swe.url, "https://careers.chewy.com/us/en/job/R31257")
        ph.detail("careers.chewy.com", swe)
        self.assertIn("Chewy", swe.description_html)  # JSON-LD description
        self.assertEqual(swe.posted_at, "2026-11-02")  # listing date kept over JSON-LD render date

    def test_not_a_phenom_site(self):
        f, _ = fetchers([("POST", r"/widgets", {"something": "else"})])
        with self.assertRaises(BoardGone):
            f["phenom"].list_jobs("example.com")


class JibeTest(unittest.TestCase):
    def test_listing(self):
        f, _ = fetchers([("GET", r"join\.atlassian\.com/api/jobs\?page=1&limit=100", fixture_json("jibe_atlassian.json"))])
        jobs = {j.id: j for j in f["jibe"].list_jobs("join.atlassian.com").jobs}
        self.assertEqual(jobs["27536"].title, "Infrastructure Engineer, DX")
        self.assertEqual(jobs["27536"].posted_at, "2026-11-30T19:04:00Z")
        self.assertIn("Working at Atlassian", jobs["27536"].description_html)


class IcimsTest(unittest.TestCase):
    def test_sitemap_listing_and_jsonld_detail(self):
        f, _ = fetchers([
            ("GET", r"careers-peraton\.icims\.com/sitemap\.xml", (200, fixture("icims_peraton_sitemap.xml"), {"content-type": "application/xml"})),
            ("GET", r"careers-peraton\.icims\.com/jobs/168627/", fixture("icims_peraton_job.html")),
        ])
        ic = f["icims"]
        jobs = ic.list_jobs("careers-peraton").jobs
        self.assertEqual([j.id for j in jobs], ["168627", "174406", "168626"])  # /jobs/intro skipped
        self.assertEqual(jobs[2].title, "Middle East And Africa Intelligence Team Lead (Marc)")  # from the URL slug
        ic.detail("careers-peraton", jobs[0])
        self.assertEqual(jobs[0].title, "Europe / Eurasia Intelligence Team Lead Senior (EERC)")  # exact JSON-LD title
        self.assertEqual(jobs[0].posted_at, "2026-11-20T05:00:00Z")
        self.assertNotIn("UNAVAILABLE", jobs[0].location)


class SuccessFactorsTest(unittest.TestCase):
    def test_rss(self):
        f, _ = fetchers([
            ("GET", r"jobs\.bokf\.com/sitemap\.xml", fixture("successfactors_bokf.xml")),
            ("GET", r"jobs\.bokf\.com/job/", '<meta itemprop="datePosted" content="Fri Nov 20 00:00:00 UTC 2026">'),
        ])
        sf = f["successfactors"]
        jobs = {j.id: j for j in sf.list_jobs("jobs.bokf.com").jobs}
        it = jobs["1452628000"]
        self.assertEqual(it.title, "IT Team Manager")
        self.assertEqual(it.location, "Tulsa, OK, US, 74101")
        self.assertNotIn("&lt;", it.description_html)
        self.assertTrue(it.needs_detail)  # this feed has no pubDate
        sf.detail("jobs.bokf.com", it)
        self.assertEqual(it.posted_at, "2026-11-20")

    def test_plain_sitemap_is_gone(self):
        f, _ = fetchers([("GET", r"sitemap\.xml", "<urlset></urlset>")])
        with self.assertRaises(BoardGone):
            f["successfactors"].list_jobs("example.com")


class OracleCloudTest(unittest.TestCase):
    def test_sites_and_listing(self):
        f, http = fetchers([
            ("GET", r"recruitingCESites", fixture_json("oraclecloud_jpmc_sites.json")),
            ("GET", r"recruitingCEJobRequisitions\?", fixture_json("oraclecloud_jpmc_page0.json")),
        ])
        jobs = f["oraclecloud"].list_jobs("jpmc.fa.oraclecloud.com", cutoff_days=14).jobs
        self.assertEqual(len(jobs), 3)  # same 3 reqs from each of the 3 active sites, de-duplicated
        sites = [u for m, u in http.fake.calls if "siteNumber=" in u]
        self.assertEqual([u.split("siteNumber=")[1].split(",")[0] for u in sites], ["CX_1001", "CX_1002", "CX_2001"])
        sre = [j for j in jobs if j.title == "Site Reliability Engineer II"][0]
        self.assertEqual(sre.posted_at, "2026-11-30")
        self.assertIn("/sites/CX_1001/job/210747513", sre.url)


class BambooTest(unittest.TestCase):
    def test_list_and_detail(self):
        f, _ = fetchers([
            ("GET", r"munichre\.bamboohr\.com/careers/list", fixture_json("bamboohr_munichre_list.json")),
            ("GET", r"munichre\.bamboohr\.com/careers/73/detail", fixture_json("bamboohr_munichre_detail.json")),
        ])
        bh = f["bamboohr"]
        j = bh.list_jobs("munichre").jobs[0]
        self.assertEqual((j.id, j.title, j.location), ("73", "Development Manager", "Dublin, Dublin"))
        bh.detail("munichre", j)
        self.assertIn("Munich Re", j.description_html)
        self.assertEqual(j.location, "Dublin, Dublin, Ireland")


class ComeetTest(unittest.TestCase):
    def test_known_uid(self):
        f, _ = fetchers([
            ("GET", r"www\.comeet\.com/jobs/cyera/17\.008", fixture("comeet_cyera_page.html")),
            ("GET", r"www\.comeet\.co/careers-api/2\.0/company/17\.008/positions\?token=7182A9", (200, fixture_json("comeet_cyera_positions.json"))),
        ])
        jobs = f["comeet"].list_jobs("cyera").jobs
        self.assertEqual(jobs[0].title, "Manager, Technical Support")
        self.assertIsNone(jobs[0].posted_at)  # Comeet has no publish date: first_seen is used
        self.assertIn("<h3>", jobs[0].description_html)


class EightfoldTest(unittest.TestCase):
    def test_v2_listing_with_configured_domain(self):
        f, _ = fetchers([("GET", r"netflix\.eightfold\.ai/api/apply/v2/jobs\?domain=netflix\.com&start=0", fixture_json("eightfold_netflix_v2.json"))],
                        eightfold_domains={"netflix": "netflix.com"})
        jobs = f["eightfold"].list_jobs("netflix").jobs
        self.assertEqual(jobs[1].title, "Manager, Talent Tech Engineering")
        self.assertEqual(jobs[1].posted_at, "2026-11-30")  # t_create epoch seconds at midnight UTC = date
        self.assertTrue(jobs[1].url.startswith("https://explore.jobs.netflix.net/careers/job/"))
        self.assertTrue(jobs[1].needs_detail)

    def test_domain_from_careers_page(self):
        f, _ = fetchers([
            ("GET", r"/careers$", '<html><script>var x="/api/apply/v2/jobs?domain=netflix.com&num=10"</script></html>'),
            ("GET", r"api/apply/v2/jobs\?domain=netflix\.com", fixture_json("eightfold_netflix_v2.json")),
        ])
        self.assertEqual(len(f["eightfold"].list_jobs("netflix").jobs), 3)


class DayforceTest(unittest.TestCase):
    def test_empty_board(self):
        f, _ = fetchers([
            ("GET", r"/api/geo/mufg/sitecontext/mufg/CANDIDATEPORTAL/en-US", fixture_json("dayforce_mufg_sitecontext.json")),
            ("GET", r"/api/auth/csrf", {"csrfToken": "abc"}),
            ("POST", r"/api/geo/mufg/jobposting/search", {"jobPostings": [], "maxCount": 0, "offset": 0, "count": 0}),
        ])
        self.assertEqual(f["dayforce"].list_jobs("mufg").jobs, [])


if __name__ == "__main__":
    unittest.main()
