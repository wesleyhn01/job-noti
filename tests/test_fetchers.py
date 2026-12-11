"""Fetchers against recorded responses (tests/fixtures, recorded 2026-11-30 from the live endpoints)."""
import unittest

from jobnoti.ats import make_fetchers
from jobnoti.config import DEFAULTS
from jobnoti.http import Blocked, BoardGone, FetchError
from jobnoti.places import split_places

from helpers import FakeHttp, fixture, fixture_json


def fetchers(routes, **cfg):
    http = FakeHttp(routes)
    return make_fetchers(http, {**DEFAULTS, **cfg}), http


class GreenhouseTest(unittest.TestCase):
    def routes(self, listing_status=200, etag='W/"abc"'):
        return [
            ("GET", r"/v1/boards/discord/jobs/8942144002\?pay_transparency=true", fixture_json("greenhouse_discord_detail.json")),
            ("GET", r"boards-api\.greenhouse\.io/v1/boards/discord/jobs$",
             (listing_status, fixture_json("greenhouse_discord.json") if listing_status == 200 else "", {"ETag": etag})),
        ]

    def test_light_listing_then_detail(self):
        f, http = fetchers(self.routes())
        gh = f["greenhouse"]
        jobs = {j.id: j for j in gh.list_jobs("discord").jobs}
        self.assertEqual(len(jobs), 3)
        de = jobs["8942144002"]
        self.assertEqual(de.title, "Data Engineer")
        self.assertEqual(de.posted_at, "2026-11-26T01:13:44Z")  # first_published -05:00 -> UTC
        self.assertEqual(de.location, "San Francisco Bay Area")
        self.assertTrue(de.needs_detail)
        self.assertIsNone(de.description_html)  # listing fetched without content
        gh.detail("discord", de)
        self.assertNotIn("&lt;", de.description_html)  # entity-escaped content decoded
        self.assertRegex(de.salary.text(), r"^\$\d+k–\$\d+k/yr$")
        self.assertNotIn("content=true", http.fake.calls[0][1])

    def test_closed_posting_raises_posting_gone(self):
        from jobnoti.http import PostingGone
        from jobnoti.models import Job
        f, _ = fetchers([("GET", r"/jobs/123\?pay_transparency=true", (404, {"status": 404}))])
        with self.assertRaises(PostingGone):
            f["greenhouse"].detail("discord", Job(id="123", title="SWE", url="u"))
        f, _ = fetchers([("GET", r"/wday/cxs/x/Ext/job/Austin/SWE_R1", (404, ""))])
        with self.assertRaises(PostingGone):
            f["workday"].detail("x.wd1.myworkdayjobs.com", Job(id="R1", title="SWE", url="u", extra={"site": "Ext", "path": "/job/Austin/SWE_R1"}))
        f, _ = fetchers([("GET", r"/postings/9", (404, {"message": "not found"}))])
        with self.assertRaises(PostingGone):
            f["smartrecruiters"].detail("acme", Job(id="9", title="SWE", url="u"))

    def test_built_urls_count_as_closed_only_once_the_pattern_worked(self):
        """Phenom, Eightfold and Taleo build posting URLs themselves: a 404 drops the posting only after
        another posting of the board answered at a URL built the same way (else: a wrong pattern)."""
        from jobnoti.http import PostingGone
        from jobnoti.models import Job
        cases = [
            ("phenom", "careers.chewy.com",
             [("GET", r"/job/OK1$", fixture("phenom_chewy_job.html")), ("GET", r"/job/", (404, ""))],
             lambda i: Job(id=i, title="SWE", url=f"https://careers.chewy.com/us/en/job/{i}")),
            ("eightfold", "netflix",
             [("GET", r"/jobs/OK1\?", {"job_description": "<p>x</p>"}), ("GET", r"/api/apply/v2/jobs/", (404, {}))],
             lambda i: Job(id=i, title="SWE", url="u")),
            ("taleo", "acme.taleo.net",
             [("GET", r"job=OK1", '<input id="initialHistory" value="a!|!!*!Build things"/>'),
              ("GET", r"job=CLOSED", "<p>This job is no longer available.</p>"), ("GET", r"job=", (404, ""))],
             lambda i: Job(id=i, title="SWE", url=f"https://acme.taleo.net/careersection/ex/jobdetail.ftl?job={i}")),
        ]
        for ats, board, routes, job in cases:
            f, _ = fetchers(routes, eightfold_domains={"netflix": "netflix.com", "other-board": "other.com"})
            fx = f[ats]
            fx.detail(board, job("GONE0"))  # nothing has answered yet: kept
            fx.detail(board, job("OK1"))
            with self.assertRaises(PostingGone, msg=ats):
                fx.detail(board, job("GONE1"))
            if ats == "taleo":
                with self.assertRaises(PostingGone):
                    fx.detail(board, job("CLOSED"))
            fx.detail("other-board", job("GONE2"))  # proof is per board

    def test_cornerstone_gone_only_without_a_public_site(self):
        from jobnoti.http import BoardGone, FetchError
        for spec, err in (((302, "", {"Location": "https://acme.csod.com/login"}), BoardGone),
                          ((404, ""), BoardGone),
                          ((200, "<h1>Down for maintenance</h1>"), FetchError)):
            f, _ = fetchers([("GET", r"acme\.csod\.com/ats/careersite/search\.aspx", spec)])
            with self.assertRaises(err, msg=str(spec)) as cm:
                f["cornerstone"].list_jobs("acme")
            self.assertEqual(type(cm.exception) is BoardGone, err is BoardGone, str(spec))

    def test_pay_ranges_of_several_regions_become_one_span(self):
        from jobnoti.ats.greenhouse import gh_salary
        ranges = [{"min_cents": 11040000, "max_cents": 16560000, "currency_type": "USD", "title": "Colorado"},
                  {"min_cents": 12700000, "max_cents": 19050000, "currency_type": "USD", "title": "California"}]
        self.assertEqual(gh_salary(ranges).text(), "$110.4k–$190.5k/yr")
        self.assertEqual(gh_salary([{"min_cents": 5000, "max_cents": 6000, "title": "Hourly"}]).text(), "$50–$60/hr")
        self.assertIsNone(gh_salary([]))

    def test_unchanged_listing_uses_etag(self):
        f, http = fetchers(self.routes())
        gh = f["greenhouse"]
        gh.conditional = True
        gh.list_jobs("discord")
        self.assertEqual(gh.cache["etag:greenhouse/discord"]["etag"], 'W/"abc"')
        f2, http2 = fetchers(self.routes(listing_status=304))
        gh2 = f2["greenhouse"]
        gh2.cache, gh2.conditional = gh.cache, True
        listing = gh2.list_jobs("discord")
        self.assertTrue(listing.unchanged)
        self.assertEqual(listing.jobs, [])

    def test_etag_sent_only_when_conditional(self):
        cache = {"etag:greenhouse/discord": {"etag": 'W/"abc"', "url": "https://boards-api.greenhouse.io/v1/boards/discord/jobs"}}
        for conditional in (False, True):
            f, http = fetchers(self.routes())
            gh = f["greenhouse"]
            gh.cache, gh.conditional = dict(cache), conditional  # preview and check run unconditional
            gh.list_jobs("discord")
            self.assertEqual("If-None-Match" in http.fake.sent_headers[0], conditional)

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
        self.assertEqual(acc.salary.text(), "$75.6k–$94.6k/yr")
        self.assertEqual(acc.posted_at, "2026-11-13T10:27:28Z")  # createdAt 1794565648197 ms
        self.assertIn("<h3>", acc.description_html)  # lists stitched in
        self.assertIsNone(jobs[1].salary)
        self.assertEqual((acc.workplace, jobs[1].workplace), ("hybrid", "onsite"))

    def test_document_not_found(self):
        f, _ = fetchers([("GET", r"lever", {"ok": False, "error": "Document not found"})])
        with self.assertRaises(BoardGone):
            f["lever"].list_jobs("nope")


class AshbyTest(unittest.TestCase):
    def test_listing_with_compensation(self):
        f, _ = fetchers([("GET", r"api\.ashbyhq\.com/posting-api/job-board/cognition\?includeCompensation=true", fixture_json("ashby_cognition.json"))])
        jobs = {j.title: j for j in f["ashby"].list_jobs("cognition").jobs}
        self.assertEqual(jobs["Applied AI Engineer"].salary.text(), "$180k–$225k/yr")
        self.assertEqual(jobs["Applied AI Engineer"].workplace, "onsite")
        self.assertEqual(jobs["Network Engineer"].posted_at, "2026-09-16T00:16:06Z")
        self.assertIsNone(jobs["Network Engineer"].salary)


class SeenDescriptionsTest(unittest.TestCase):
    """Only new postings are matched and sent: descriptions of postings already seen are not kept."""

    def test_lever_keeps_descriptions_of_new_postings_only(self):
        f, _ = fetchers([("GET", r"api\.lever\.co/v0/postings/spotify\?mode=json&skip=0", (200, fixture_json("lever_spotify.json")))])
        first, second = f["lever"].list_jobs("spotify").jobs
        f, _ = fetchers([("GET", r"api\.lever\.co/v0/postings/spotify\?mode=json&skip=0", (200, fixture_json("lever_spotify.json")))])
        jobs = f["lever"].list_jobs("spotify", known={first.id}).jobs
        self.assertEqual([j.id for j in jobs], [first.id, second.id])  # every id is still listed
        self.assertIsNone(jobs[0].description_html)
        self.assertEqual(jobs[1].description_html, second.description_html)
        self.assertEqual(jobs[0].salary.text(), "$75.6k–$94.6k/yr")  # the rest of the posting is unchanged

    def test_ashby_keeps_descriptions_of_new_postings_only(self):
        route = [("GET", r"api\.ashbyhq\.com/posting-api/job-board/cognition", fixture_json("ashby_cognition.json"))]
        f, _ = fetchers(route)
        before = f["ashby"].list_jobs("cognition").jobs
        seen = before[0]
        f, _ = fetchers(route)
        after = {j.id: j for j in f["ashby"].list_jobs("cognition", known={seen.id}).jobs}
        self.assertIsNone(after[seen.id].description_html)
        self.assertTrue(all(after[j.id].description_html == j.description_html for j in before[1:]))

    def test_drop_seen_descriptions(self):
        from jobnoti.models import Job, Listing, drop_seen_descriptions
        listing = Listing([Job(id="a", title="A", url="u", description_html="<p>a</p>"),
                           Job(id="b", title="B", url="u", description_html="<p>b</p>")])
        drop_seen_descriptions(listing, {"a"})
        self.assertEqual([j.description_html for j in listing.jobs], [None, "<p>b</p>"])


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
        self.assertEqual(j.location, "New York, New York, United States")
        self.assertEqual(j.workplace, "remote")

    def test_ip_block_is_reported_without_retrying(self):
        f, http = fetchers([("GET", r"workable", (429, "Too many requests for resources that do not exist (404). Access is temporarily blocked."))])
        with self.assertRaises(Blocked):
            f["workable"].list_jobs("huggingface")
        self.assertEqual(len(http.fake.calls), 1)


def _lever_page(start, n):
    return [{"id": f"id{start + i}", "text": f"Software Engineer {start + i}", "hostedUrl": f"https://jobs.lever.co/x/{start + i}",
             "createdAt": 1796000000000, "categories": {"location": "Remote"}} for i in range(n)]


class PagedEtagTest(unittest.TestCase):
    def test_lever_skips_unchanged_pages(self):
        pages = {0: _lever_page(0, 100), 1: _lever_page(100, 100), 2: _lever_page(200, 7)}
        routes = [("GET", rf"skip={k * 100}&", (200, v, {"ETag": f'"p{k}"'})) for k, v in pages.items()]
        f, http = fetchers(routes)
        lv = f["lever"]
        lv.conditional = True
        self.assertEqual(len(lv.list_jobs("x").jobs), 207)
        # next run: pages 0 and 2 unchanged, page 1 changed
        routes = [("GET", r"skip=0&", (304, "")), ("GET", r"skip=100&", (200, _lever_page(100, 100), {"ETag": '"p1b"'})),
                  ("GET", r"skip=200&", (304, ""))]
        f2, http2 = fetchers(routes)
        lv2 = f2["lever"]
        lv2.cache, lv2.conditional = lv.cache, True
        listing = lv2.list_jobs("x")
        self.assertEqual(len(listing.jobs), 100)  # only the changed page is parsed
        # ...and the unchanged pages' ids come from their saved ETag entries: still a complete listing,
        # so ids that left the board can age out of `seen` (they stayed forever before)
        self.assertTrue(listing.complete)
        self.assertEqual(len(listing.still_listed), 107)
        self.assertEqual(len(http2.fake.calls), 3)
        # an ETag saved by an older version (no ids): unknown pages, so not complete
        old_cache = {k: {kk: vv for kk, vv in v.items() if kk != "ids"} for k, v in lv.cache.items()}
        f4, _ = fetchers(routes)
        lv4 = f4["lever"]
        lv4.cache, lv4.conditional = old_cache, True
        self.assertFalse(lv4.list_jobs("x").complete)
        # all pages unchanged: the board is unchanged
        f3, _ = fetchers([("GET", r"lever", (304, ""))])
        lv3 = f3["lever"]
        lv3.cache, lv3.conditional = lv2.cache, True
        self.assertTrue(lv3.list_jobs("x").unchanged)

    def _sr_page(self, ids, released="2026-11-30T10:00:00Z", total=300):
        return {"offset": 0, "limit": 100, "totalFound": total,
                "content": [{"id": str(i), "name": "Software Engineer", "releasedDate": released, "location": {}} for i in ids]}

    def test_smartrecruiters_stops_at_known_postings(self):
        routes = [("GET", r"offset=0", self._sr_page(range(0, 100))), ("GET", r"offset=100", self._sr_page(range(100, 200))),
                  ("GET", r"offset=200", self._sr_page(range(200, 300)))]
        f, http = fetchers(routes)
        listing = f["smartrecruiters"].list_jobs("Co", known={str(i) for i in range(5, 300)})
        self.assertEqual(len(http.fake.calls), 2)  # page 2 is all known: stop
        self.assertFalse(listing.complete)
        f, http = fetchers(routes)
        self.assertEqual(len(f["smartrecruiters"].list_jobs("Co").jobs), 300)  # first read: everything

    def test_smartrecruiters_unchanged_first_page_means_nothing_new(self):
        f, http = fetchers([("GET", r"offset=0", (304, ""))])
        sr = f["smartrecruiters"]
        sr.conditional = True
        sr.cache = {"etag:smartrecruiters/Co": {"etag": '"a"', "url": "https://api.smartrecruiters.com/v1/companies/Co/postings?limit=100&offset=0"}}
        self.assertTrue(sr.list_jobs("Co").unchanged)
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
        self.assertEqual(fs.id, "R1006647-1")  # the requisition number: stable when the title or city is edited
        self.assertEqual(fs.extra["path"], "/job/McLean-VA/Full-stack-Engineer-4--Shopping-Tech--Remote---Eligible-_R1006647-1")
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

    def test_known_page_stop_quick_check_and_daily_deep_read(self):
        def page(offset):
            return {"total": 400, "jobPostings": [{"title": "Software Engineer", "externalPath": f"/job/X/SE_{offset + i}",
                                                   "postedOn": "Posted Today"} for i in range(20)]}
        def read(**kw):
            http.fake.routes[1][2][:] = [page(o) for o in range(0, 400, 20)] + [page(0)]
            before = len(http.fake.calls)
            listing = wd.list_jobs("x.wd1.myworkdayjobs.com", cutoff_days=14, known=known, **kw)
            return listing, sum(1 for m, _ in http.fake.calls[before:] if m == "POST")
        f, http = fetchers([("GET", r"robots\.txt", "User-agent: *\nAllow: /Site/"), ("POST", r"/jobs$", [page(0)])])
        wd = f["workday"]
        known = {f"/job/X/SE_{i}" for i in range(3, 400)}
        listing, posts = read()  # no deep read on record: this one goes down to the age cutoff
        self.assertEqual((posts, listing.complete), (20, True))
        listing, posts = read()  # page 1 has new ids, page 2 is all seen: stop
        self.assertEqual((posts, listing.complete), (2, False))
        self.assertEqual({j.id for j in listing.jobs if j.id not in known}, {"/job/X/SE_0", "/job/X/SE_1", "/job/X/SE_2"})
        listing, posts = read(quick=True)  # quick check: page 1 only
        self.assertEqual((posts, listing.complete, len(listing.jobs)), (1, False, 20))
        wd.cache["workday-deep:x.wd1.myworkdayjobs.com"]["at"] = "2026-01-01T00:00:00Z"  # a day+ ago
        listing, posts = read()
        self.assertEqual(posts, 20)
        wd.cache["workday-deep:x.wd1.myworkdayjobs.com"]["at"] = "2026-01-01T00:00:00Z"
        wd._deep_left = 0  # this run's deep reads used up: a normal read, the deep one waits
        listing, posts = read()
        self.assertEqual(posts, 2)
        f2, _ = fetchers([("GET", r"robots\.txt", "User-agent: *\nAllow: /Site/"), ("POST", r"/jobs$", [page(0)])],
                         workday_known_stop_pages=0)
        self.assertTrue(f2["workday"].supports_quick)

    def test_job_ids(self):
        from jobnoti.ats.workday import workday_job_id
        self.assertEqual(workday_job_id("/job/Houston-TX/Senior-Data-Analyst---Global-Payment-Network_R1003241-1"), "R1003241-1")
        self.assertEqual(workday_job_id("/job/Remote-USA/Senior-Engineer_JR-0012345"), "JR-0012345")
        self.assertEqual(workday_job_id("/job/X/SE_0"), "/job/X/SE_0")  # too short to be a requisition number
        self.assertEqual(workday_job_id("/job/Austin/Engineer_Lead"), "/job/Austin/Engineer_Lead")  # no digit
        wd = make_fetchers(None, DEFAULTS)["workday"]
        self.assertEqual(wd.migrate_id("/job/McLean-VA/Full-stack-Engineer-4_R1006647-1"), "R1006647-1")
        self.assertIsNone(wd.migrate_id("R1006647-1"))  # already migrated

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

    def test_every_location_of_a_multi_location_posting(self):
        data = fixture_json("phenom_chewy.json")
        job = data["refineSearch"]["data"]["jobs"][0]
        job["multi_location"] = ["Minneapolis, MN", "McLean, VA"]
        f, _ = fetchers([("POST", r"careers\.chewy\.com/widgets", data)])
        jobs = {j.id: j for j in f["phenom"].list_jobs("careers.chewy.com").jobs}
        got = jobs[job["jobSeqNo"]]
        self.assertEqual(got.location, "Minneapolis, MN; McLean, VA")
        self.assertIn("VA", {st for pl in split_places(got.location) for st in pl.states})
        # A single place keeps the fuller primary text
        other = [j for j in jobs.values() if j.id != job["jobSeqNo"]][0]
        self.assertTrue(other.location.endswith("United States of America"))

    def test_unexpected_answer_is_an_error_not_gone(self):
        f, _ = fetchers([("POST", r"/widgets", {"something": "else"})])
        with self.assertRaises(FetchError):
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
        from jobnoti.ats.icims import title_from_slug
        self.assertEqual(title_from_slug("sr.-it-help-desk-analyst-ii"), "Sr. IT Help Desk Analyst II")  # IT stays IT
        self.assertEqual(title_from_slug("c%2B%2B-software-engineer"), "C++ Software Engineer")
        self.assertEqual(title_from_slug("IT-Specialist"), "IT Specialist")  # capitals already there are kept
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

    def test_maintenance_page_is_an_error_not_gone(self):
        f, _ = fetchers([("GET", r"sitemap\.xml", "<html><body>We'll be back soon</body></html>")])
        with self.assertRaises(FetchError):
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
        # Every place, not only the first: Los Gatos, New York and Los Angeles
        self.assertEqual(jobs[2].location, "Los Gatos,California,United States of America; "
                         "New York,New York,United States of America; Los Angeles,California,United States of America")
        self.assertEqual({st for pl in split_places(jobs[2].location) for st in pl.states}, {"CA", "NY"})

    def test_domain_from_careers_page(self):
        f, _ = fetchers([
            ("GET", r"/careers$", '<html><script>var x="/api/apply/v2/jobs?domain=netflix.com&num=10"</script></html>'),
            ("GET", r"api/apply/v2/jobs\?domain=netflix\.com", fixture_json("eightfold_netflix_v2.json")),
        ])
        self.assertEqual(len(f["eightfold"].list_jobs("netflix").jobs), 3)


class EightfoldOrderTest(unittest.TestCase):
    """Early stop only on boards proven to list newest first; every page re-checks the order."""
    DAY = 86400
    T0 = 1796083200  # 2026-12-01T00:00:00Z

    def page(self, ids, step=-1, start_t=None, count=60):
        t = start_t if start_t is not None else self.T0
        return {"count": count, "positions": [{"id": i, "name": "Software Engineer", "t_create": t + k * step * 3600}
                                              for k, i in enumerate(ids)]}

    def fetch(self, routes, known=None, cutoff=14, cache=None):
        f, http = fetchers(routes, eightfold_domains={"acme": "acme.com"})
        ef = f["eightfold"]
        if cache is not None:
            ef.cache = cache
        listing = ef.list_jobs("acme", cutoff_days=cutoff, known=known)
        return listing, [u for m, u in http.fake.calls], ef.cache

    def test_default_order_proven_then_stops_at_seen_page(self):
        routes = [("GET", r"start=0&num=10$", self.page(range(1, 11))),
                  ("GET", r"start=10&num=10$", self.page(range(11, 21), start_t=self.T0 - 10 * 3600)),
                  ("GET", r"start=20&num=10$", self.page(range(21, 31), start_t=self.T0 - 20 * 3600))]
        known = {str(i) for i in range(4, 61)}
        listing, calls, cache = self.fetch(routes, known=known)
        self.assertEqual(len(calls), 2)  # page 1 has new ids, page 2 is all seen: stop
        self.assertFalse(listing.complete)
        self.assertEqual(cache["eightfold-order:acme"]["sort"], "")

    def test_sort_param_used_when_default_order_is_not_newest_first(self):
        routes = [("GET", r"start=0&num=10&sort_by=timestamp$", self.page(range(1, 11))),
                  ("GET", r"start=0&num=10$", self.page(range(1, 11), step=+1)),
                  ("GET", r"start=10&num=10&sort_by=timestamp$", self.page(range(11, 21), start_t=self.T0 - 10 * 3600))]
        listing, calls, cache = self.fetch(routes, known={str(i) for i in range(4, 61)})
        self.assertEqual(cache["eightfold-order:acme"]["sort"], "&sort_by=timestamp")
        self.assertTrue(all("sort_by" in u for u in calls[1:]))
        self.assertFalse(listing.complete)

    def test_unproven_or_broken_order_reads_everything(self):
        unsorted = [("GET", r"start=(\d+)&num=10", self.page(range(1, 11), step=+1, count=30))]
        listing, calls, cache = self.fetch(unsorted, known={str(i) for i in range(1, 61)})
        self.assertIsNone(cache["eightfold-order:acme"]["sort"])
        self.assertEqual(sum("sort_by" not in u for u in calls), 3)  # all 3 pages, as before
        self.assertTrue(listing.complete)
        # cached as newest first, but page 2 jumps back up: trust dropped, read on to the end
        broken = [("GET", r"start=0&num=10$", self.page(range(1, 11), count=30)),
                  ("GET", r"start=10&num=10$", self.page(range(11, 21), start_t=self.T0 + 5 * self.DAY, count=30)),
                  ("GET", r"start=20&num=10$", self.page(range(21, 31), start_t=self.T0 - 9 * 3600, count=30))]
        cache = {"eightfold-order:acme": {"sort": "", "at": "2026-12-01T00:00:00Z"}}
        listing, calls, cache = self.fetch(broken, known={str(i) for i in range(2, 61)}, cache=cache)  # 1 is new
        self.assertEqual(len(calls), 3)
        self.assertTrue(listing.complete)
        self.assertIsNone(cache["eightfold-order:acme"]["sort"])

    def test_error_page_is_not_a_complete_listing(self):
        routes = [("GET", r"start=0&num=10$", self.page(range(1, 11), step=+1, count=30)),
                  ("GET", r"start=10&num=10$", (400, {"message": "bad request"}))]
        with self.assertRaises(FetchError):
            self.fetch(routes)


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
