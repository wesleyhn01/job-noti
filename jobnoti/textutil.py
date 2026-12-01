"""HTML -> text blocks, boilerplate skipping, and the one-sentence summary."""
from __future__ import annotations

import html
import re
from dataclasses import dataclass
from html.parser import HTMLParser

BLOCK_TAGS = {
    "p", "div", "li", "ul", "ol", "br", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "td", "th",
    "section", "article", "header", "footer", "blockquote", "pre", "table", "dd", "dt", "hr",
}
HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
SKIP_TAGS = {"script", "style", "noscript", "template", "svg"}


@dataclass
class Block:
    text: str
    heading: bool = False
    item: bool = False


class _Blocks(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: list[Block] = []
        self.buf: list[str] = []
        self.skip = 0
        self.heading = 0
        self.item = False
        self.bold_only = True  # every text chunk of the current block sits inside <b>/<strong>
        self.bold = 0

    def _flush(self):
        text = re.sub(r"\s+", " ", "".join(self.buf)).strip()
        if text:
            short = len(text) <= 80
            is_heading = bool(self.heading) or (self.bold_only and short and not self.item) or (
                short and text.endswith(":") and len(text.split()) <= 8
            )
            self.blocks.append(Block(text, heading=is_heading, item=self.item))
        self.buf = []
        self.bold_only = True
        self.item = False

    def handle_starttag(self, tag, attrs):
        if tag in SKIP_TAGS:
            self.skip += 1
        elif tag in BLOCK_TAGS:
            self._flush()
            if tag in HEADING_TAGS:
                self.heading += 1
            if tag == "li":
                self.item = True
        elif tag in ("b", "strong"):
            self.bold += 1

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
        elif tag in BLOCK_TAGS:
            self._flush()
            if tag in HEADING_TAGS:
                self.heading = max(0, self.heading - 1)
        elif tag in ("b", "strong"):
            self.bold = max(0, self.bold - 1)

    def handle_startendtag(self, tag, attrs):
        if tag in ("br", "hr"):
            self._flush()

    def handle_data(self, data):
        if self.skip:
            return
        if data.strip() and not self.bold and not self.heading:
            self.bold_only = False
        self.buf.append(data)

    def close(self):
        super().close()
        self._flush()


def normalize_html(s: str | None) -> str:
    """Some platforms send entity-escaped HTML ("&lt;p&gt;..."); decode it once so it parses as HTML."""
    if not s:
        return ""
    if s.count("&lt;") > s.count("<"):
        s = html.unescape(s)
    return s


def html_blocks(s: str | None) -> list[Block]:
    s = normalize_html(s)
    if not s:
        return []
    if "<" not in s:  # plain text: one block per line
        return [Block(re.sub(r"\s+", " ", ln).strip()) for ln in s.splitlines() if ln.strip()]
    p = _Blocks()
    p.feed(s)
    p.close()
    clean = lambda t: t.replace("\xa0", " ").replace("\ufeff", "").replace("\u200b", "").strip()  # noqa: E731
    return [Block(clean(b.text), b.heading, b.item) for b in p.blocks if clean(b.text)]


def html_to_text(s: str | None) -> str:
    return "\n".join(b.text for b in html_blocks(s))


# --- boilerplate -------------------------------------------------------------------------------

# Headings that open a section we never summarize or mine.
SKIP_HEADING = re.compile(
    r"^(about (us|the company|the team|our company)|about [A-Z][\w&.,' -]{1,40}$|who we are|our (company|story|mission|values|culture)"
    r"|company (overview|description)|why (join|work)|life at|benefits|perks|what we offer|our benefits|total rewards"
    r"|compensation( and| &) benefits|pay (transparency|range)|salary|equal (employment )?opportunity|eeo|diversity"
    r"|accommodation|reasonable accommodation|disclaimer|privacy|legal|notice to|e-verify|working at\b|commitment to"
    r"|[\w&.' -]{1,40} overview$|who you('|’)?ll work with|our team$)",
    re.I,
)
# Headings that start the role description proper.
ROLE_HEADING = re.compile(
    r"^(?:(?:key|primary|main|essential|core|your|the|job|position|role|basic|general)\s+)*"
    r"(about (the|this) (role|job|position|opportunity|team)|the role|role|role (overview|summary|description)"
    r"|job (description|summary|overview|duties)|position (summary|overview|description)|overview( of (the )?(role|position))?"
    r"|the opportunity|opportunity|what you('|’)?ll (do|be doing|work on)|what you will do|responsibilities|duties"
    r"|duties (and|&) responsibilities|the job|in this role|day[- ]to[- ]day|summary|description|the position"
    r"|purpose of (the )?(role|job|position)|our opportunity|your impact|the impact you('|’)?ll (make|have)|mission of the role"
    r"|the work|the challenge|your mission|what you('|’)?ll be working on|a day in the life|position|job)\s*:?$",
    re.I,
)
QUAL_HEADING = re.compile(
    r"(qualifications|requirements|what you('|’)?ll (need|bring)|what we('|’)?re looking for|who you are|you (have|bring|might be)"
    r"|skills|experience|minimum|basic|preferred|required|must have|nice to have|education|about you|you are)",
    re.I,
)
BOILERPLATE = re.compile(
    r"(equal (employment )?opportunity|without regard to|regardless of (race|age|gender)|reasonable accommodation"
    r"|e-verify|affirmative action|protected veteran|disabilit(y|ies) status|sexual orientation|gender identity"
    r"|benefits (include|package)|401\s?\(?k\)?|medical, dental|dental,? (and )?vision|paid (time off|parental)|pto\b"
    r"|pay (range|transparency)|salary range|base (pay|salary) (range|for)|compensation (range|for this)"
    r"|background (check|investigation)|privacy (notice|policy)|applicant|#li-|recruit(ing|ment) (fraud|scam)"
    r"|click (here|apply)|apply (now|today)|to apply|job (id|req|requisition)|req(uisition)? (id|#|number)"
    r"|this (job|position) (description|posting) (is|may)|we are an? equal|drug[- ]free|at[- ]will)",
    re.I,
)
LABEL_LINE = re.compile(r"^[A-Z][\w /&()-]{1,40}:\s*\S.{0,80}$")


def is_boilerplate(text: str) -> bool:
    return bool(BOILERPLATE.search(text))


def content_blocks(blocks: list[Block]) -> list[Block]:
    """Drop the sections opened by a boilerplate heading (About us, Benefits, EEO, ...)."""
    out, skipping = [], False
    for b in blocks:
        if b.heading:
            t = b.text.strip(" :")
            if ROLE_HEADING.search(t) or QUAL_HEADING.search(t):
                skipping = False
            elif SKIP_HEADING.search(t):
                skipping = True
                continue
        if not skipping:
            out.append(b)
    return out


PREFERRED_HEADING = re.compile(r"prefer|nice[- ]to[- ]have|bonus|desired|desirable|\bplus\b|ideal|extra credit|stand out", re.I)


def drop_preferred(blocks: list[Block]) -> list[Block]:
    """Blocks without the sections under a 'Preferred qualifications' / 'Nice to have' heading."""
    out, skipping = [], False
    for b in blocks:
        if b.heading:
            skipping = bool(PREFERRED_HEADING.search(b.text))
        if not skipping:
            out.append(b)
    return out


def qualification_text(blocks: list[Block]) -> str:
    """Text of the qualifications/requirements sections, or '' when the posting has no such heading."""
    out, inside = [], False
    for b in blocks:
        if b.heading:
            t = b.text.strip(" :")
            inside = bool(QUAL_HEADING.search(t)) and not SKIP_HEADING.search(t)
            continue
        if inside:
            out.append(b.text)
    return "\n".join(out)


# --- summary -----------------------------------------------------------------------------------

_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9“\"(])")
_ABBREV_END = re.compile(r"\b(e\.g|i\.e|etc|vs|inc|ltd|co|corp|jr|sr|u\.s|dr|mr|ms|no|approx)\.$|(?<![\w.])[A-Z]\.$", re.I)


def sentences(text: str) -> list[str]:
    parts = _SENT_SPLIT.split(text.strip())
    out: list[str] = []
    for p in parts:
        if out and _ABBREV_END.search(out[-1]):
            out[-1] = out[-1] + " " + p
        else:
            out.append(p)
    return [s.strip() for s in out if s.strip()]


def _intro_re(company: str | None) -> re.Pattern:
    names = []
    if company:
        names.append(re.escape(company.split("(")[0].strip()))
        first = company.split()[0].strip(",.")
        if len(first) > 2:
            names.append(re.escape(first))
    name_alt = "|".join(names) or r"(?!x)x"
    return re.compile(
        rf"^(at\s+)?({name_alt})\b[^.]{{0,80}}\b(is|was|are|has|have|helps|builds|serves|empowers|provides)\b|^at ({name_alt})\b"
        rf"|^(we(['’]re| are)|our (mission|company|team|purpose|vision)|founded\b|join (us|our|a|the)\b)"
        rf"|^(as|at) (a|an|the) (leading|global|world)"
        rf"|\b(our (founding )?(team|company|mission|customers|investors|culture|values)|we(['’]re| are) (a|an|the|building|on a mission|proud|backed)"
        rf"|founded in|backed by|series [a-f]\b|valuation|world-class|fortune \d+|for over \d+ years|since \d{{4}}"
        rf"|right place|job hunting|building a culture|our success|great place to work)\b"
        rf"|^if you(['’]re| are)\b",
        re.I,
    )


# "<Company> is seeking a ...": names the company but describes the role.
ROLE_SENTENCE = re.compile(r"\b(is|are|we['’]re)\s+(currently\s+)?(seeking|hiring|looking for|searching for|in search of|recruiting)\b", re.I)


def _meaningful(s: str) -> bool:
    words = s.split()
    if len(words) < 6:
        return False
    if LABEL_LINE.match(s) and len(words) < 12:
        return False
    if is_boilerplate(s):
        return False
    if s.endswith(("?", "!")):  # questions and greetings ("Are you passionate about...?", "Hey, g'day!")
        return False
    letters = sum(c.isalpha() for c in s)
    return letters >= 0.6 * len(s.replace(" ", ""))


def truncate(s: str, limit: int) -> str:
    s = s.strip()
    if len(s) <= limit:
        return s
    cut = s[: limit - 1]
    if " " in cut[limit // 2 :]:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,;:-–—") + "…"


def summarize(description_html: str | None, company: str | None = None, limit: int = 200) -> str:
    """First meaningful sentence of the role description, skipping boilerplate and company intros."""
    blocks = content_blocks(html_blocks(description_html))
    if not blocks:
        return ""
    # Prefer the text after the first role heading ("About the role", "What you'll do", ...).
    start = 0
    for i, b in enumerate(blocks):
        if b.heading and ROLE_HEADING.search(b.text.strip(" :")) and not QUAL_HEADING.search(b.text):
            start = i + 1
            break
    intro = _intro_re(company)
    for pass_blocks, skip_intro in ((blocks[start:], True), (blocks, False)):
        for b in pass_blocks:
            if b.heading:
                continue
            for s in sentences(b.text):
                s = s.strip(" •·-–*")
                if not _meaningful(s):
                    continue
                if skip_intro and intro.search(s) and not ROLE_SENTENCE.search(s):
                    continue
                return truncate(s, limit)
    return ""
