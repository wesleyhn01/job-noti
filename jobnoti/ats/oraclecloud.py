"""Oracle Cloud HCM Recruiting (Candidate Experience). Board = Fusion host (jpmc.fa.oraclecloud.com).

- Sites: GET /hcmRestApi/resources/latest/recruitingCESites?onlyData=true (ORA_ACTIVE ones).
- Listing: recruitingCEJobRequisitions?finder=findReqs;siteNumber=S,limit=200,offset=N,sortBy=POSTING_DATES_DESC
  Sorted newest first, so paging stops once a page is entirely older than the age cutoff.
- Detail: recruitingCEJobRequisitionDetails?q=Id=<id> (ExternalDescriptionStr etc.), only for matches
  whose listing text is short.
"""
from __future__ import annotations

from .. import dates
from ..http import BoardGone, FetchError, json_of
from ..models import Fetcher, Job, Listing
from ..places import normalize_workplace

PAGE = 200
MAX_PAGES = 100
DETAIL_MIN = 1500


def _base(host: str) -> str:
    return f"https://{host}/hcmRestApi/resources/latest"


class OracleCloud(Fetcher):
    name = "oraclecloud"

    def _sites(self, host: str) -> list[str]:
        resp = self.http.get(f"{_base(host)}/recruitingCESites?onlyData=true", ok_statuses=(500, 503, 504))
        if resp.status_code in (404, 410):
            raise BoardGone("oraclecloud: no CE sites endpoint")
        if resp.status_code >= 400:
            return ["CX_1"]
        items = (json_of(resp) or {}).get("items") or []
        active = [s["SiteNumber"] for s in items if s.get("StatusCode") in (None, "ORA_ACTIVE")]
        return list(dict.fromkeys(active or [s["SiteNumber"] for s in items] or ["CX_1"]))

    def list_jobs(self, board, cutoff_days=None, known=None):
        host = board.lower().split("/")[0]
        jobs: dict[str, Job] = {}
        complete = True
        now = dates.utcnow()
        for site in self._sites(host):
            for page in range(MAX_PAGES):
                finder = f"findReqs;siteNumber={site},limit={PAGE},offset={page * PAGE},sortBy=POSTING_DATES_DESC"
                data = json_of(self.http.get(f"{_base(host)}/recruitingCEJobRequisitions?onlyData=true&expand=requisitionList.secondaryLocations&finder={finder}"))
                items = (data or {}).get("items") or []
                if not items:
                    raise FetchError(f"oraclecloud {site}: unexpected listing shape")
                reqs = items[0].get("requisitionList") or []
                total = int(items[0].get("TotalJobsCount") or 0)
                all_old = bool(reqs)
                for r in reqs:
                    rid = str(r["Id"])
                    posted = dates.normalize(r.get("PostedDate"))
                    age = dates.age_days(posted, now)
                    if age is None or cutoff_days is None or age <= cutoff_days + 1:
                        all_old = False
                    if rid in jobs:
                        continue
                    text = "\n\n".join(x for x in (r.get("ShortDescriptionStr"), r.get("ExternalResponsibilitiesStr"), r.get("ExternalQualificationsStr")) if x)
                    locs = [r.get("PrimaryLocation")] + [l.get("Name") for l in r.get("secondaryLocations") or []]
                    jobs[rid] = Job(
                        id=rid, title=(r.get("Title") or "").strip(),
                        url=f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{rid}",
                        location="; ".join(dict.fromkeys(l for l in locs if l)),
                        posted_at=posted, description_html=text or None,
                        needs_detail=len(text) < DETAIL_MIN,
                        workplace=normalize_workplace((r.get("WorkplaceTypeCode") or "").replace("ORA_", "") or r.get("WorkplaceType")),
                    )
                if not reqs or (page + 1) * PAGE >= total:
                    break
                if all_old or (known is not None and reqs and all(str(r["Id"]) in known for r in reqs)):
                    complete = False  # newest first: the rest is older or already seen
                    break
        return Listing(list(jobs.values()), complete=complete)

    def detail(self, board, job):
        host = board.lower().split("/")[0]
        if not job.id.replace("-", "").isalnum():
            return job
        data = json_of(self.http.get(f"{_base(host)}/recruitingCEJobRequisitionDetails?onlyData=true&q=Id={job.id}"))
        items = (data or {}).get("items") or []
        if items:
            d = items[0]
            text = "\n\n".join(x for x in (d.get("ExternalDescriptionStr"), d.get("ExternalResponsibilitiesStr"), d.get("ExternalQualificationsStr")) if x)
            job.description_html = text or job.description_html
            job.posted_at = dates.normalize(d.get("ExternalPostedStartDate")) or job.posted_at
        return job
