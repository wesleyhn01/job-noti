from .ashby import Ashby
from .comeet import Comeet
from .dayforce import Dayforce
from .eightfold import Eightfold
from .greenhouse import Greenhouse
from .icims import Icims
from .jibe import Jibe
from .lever import Lever
from .oraclecloud import OracleCloud
from .ownsites import Amazon, Apple, Avature, Google, Radancy, USAJobs
from .phenom import Phenom
from .small import BambooHR, Breezy, Cornerstone, Recruitee
from .smartrecruiters import SmartRecruiters
from .successfactors import SuccessFactors
from .taleo import Taleo
from .workable import Workable
from .workday import Workday

FETCHERS = {
    cls.name: cls
    for cls in (
        Greenhouse, Lever, Ashby, SmartRecruiters, Workable, Workday, Phenom, Jibe, Eightfold, Icims,
        SuccessFactors, Taleo, Dayforce, Comeet, OracleCloud, BambooHR, Recruitee, Breezy, Cornerstone,
        Amazon, Apple, Google, Radancy, USAJobs, Avature,
    )
}


def make_fetchers(http, cfg: dict) -> dict:
    return {name: cls(http, cfg) for name, cls in FETCHERS.items()}
