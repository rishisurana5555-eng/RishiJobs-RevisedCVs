"""
Rishi Jobs - CV branding and redaction.

Takes a candidate CV (PDF) and returns a branded copy:

  * personal contact details (email, phone, LinkedIn/URLs) are truly removed,
    not covered up - the text is deleted from the page, along with the icons
    that sat beside them
  * of the candidate's address only the area, city and state survive - the
    door, street, building and postcode go
  * a details box on the CV itself carries the recruiter's commercial details:
    current location, salary, expected salary and notice period on one row,
    the note below
  * the logo sits in a header band on every page, with a faint watermark behind
  * the candidate's own CV design is left untouched - the page is placed whole,
    never re-typeset

The candidate's name is deliberately kept.
"""

from __future__ import annotations

import io
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable

import pymupdf

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOGO_PATH = os.path.join(BASE_DIR, "templates", "logo.png")

#: English reading data (Tesseract, Apache 2.0) for text that is part of a picture.
TESSDATA_DIR = os.path.join(BASE_DIR, "templates", "tessdata")

#: Upload ceiling. Well above any real CV, low enough to keep a bad upload
#: from parking a multi-hundred-megabyte file in memory.
MAX_UPLOAD_MB = 25

# ---------------------------------------------------------------- brand ----

NAVY = (0x16 / 255, 0x21 / 255, 0x3E / 255)
TAN = (0xDD / 255, 0xA8 / 255, 0x78 / 255)
WHITE = (1, 1, 1)
INK = (0.13, 0.13, 0.13)

FONT = "helv"
FONT_BOLD = "hebo"

# The built-in base-14 fonts are Latin-1 only, so a rupee sign or an en dash
# comes out as "?". A system TrueType face is embedded when one is available.
_FONT_CANDIDATES = {
    "regular": [
        r"C:\Windows\Fonts\arial.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ],
    "bold": [
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\segoeuib.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ],
}

#: Applied only when no Unicode face could be found, so the cover degrades to
#: readable ASCII instead of a row of question marks.
_TRANSLITERATE = {
    "\u20b9": "INR ",
    "\u2014": "-",
    "\u2013": "-",
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2026": "...",
    "\u2022": "-",
}


def _find_font(kind: str) -> str | None:
    for path in _FONT_CANDIDATES[kind]:
        if os.path.exists(path):
            return path
    return None


UNICODE_REGULAR = _find_font("regular")
UNICODE_BOLD = _find_font("bold")


class Typeface:
    """Resolves the best available fonts for a page, with an ASCII fallback."""

    def __init__(self, page: "pymupdf.Page"):
        self.unicode = bool(UNICODE_REGULAR and UNICODE_BOLD)
        if self.unicode:
            page.insert_font(fontname="rjreg", fontfile=UNICODE_REGULAR)
            page.insert_font(fontname="rjbold", fontfile=UNICODE_BOLD)
            self.regular, self.bold = "rjreg", "rjbold"
        else:
            self.regular, self.bold = FONT, FONT_BOLD

    def text(self, value: str) -> str:
        if self.unicode:
            return value
        for char, replacement in _TRANSLITERATE.items():
            value = value.replace(char, replacement)
        return value.encode("latin-1", "replace").decode("latin-1")

#: Height of the logo band added above every CV page, in points. The original
#: page is scaled to fit underneath it, so the candidate's layout is preserved
#: exactly - just very slightly smaller. Set to 0 to drop the band entirely.
HEADER_BAND_HEIGHT = 54.0

#: Watermark opacity. The logo is dark navy, so anything stronger than this
#: starts competing with the CV text.
WATERMARK_OPACITY = 0.10

#: Watermark width as a fraction of the page width.
WATERMARK_SCALE = 0.55

#: How small the CV's own text may be scaled, as a fraction of its original
#: size. Anything that would go below this is left at full size and allowed to
#: run onto another page instead, leaving white space rather than text the
#: reader has to zoom in on.
#:
#: At 0.97 an 11pt CV never drops below about 10.7pt - close enough to be
#: invisible - and the allowance only exists to save a whole extra page when
#: the content overruns by a line or two. It is not a licence to shrink.
SHRINK_TOLERANCE = 0.97

#: Breathing room between the logo band and the CV content beneath it.
CONTENT_TOP_GAP = 6.0

#: A page that continues from the previous one gets a deeper top margin. Its
#: content starts mid-flow rather than with the CV's own header, so text
#: running straight into the logo band reads as cramped.
CONTINUATION_TOP_GAP = 30.0

#: A leftover strip smaller than this is not worth a page of its own - it is
#: the bottom margin of the CV, not content.
BLANK_PAGE_TOLERANCE = 24.0

#: Vertical gaps taller than this are squeezed back down to it.
#:
#: Deleting a contact block leaves a hole exactly where the text was, and a
#: PDF does not reflow to close it, so a revised CV would otherwise carry
#: obvious empty patches. Sized to sit above normal section spacing (usually
#: 20-27pt), so the CV's own rhythm is left alone and only the holes shrink.
MAX_CONTENT_GAP = 28.0

#: A new source page carries on down the sheet already in progress when at
#: least this much of it is still free, instead of always starting a fresh one.
#:
#: A CV whose first page overruns by a line or two used to leave the rest of
#: that sheet blank, because the next source page always began a new one. Set
#: to a page height to go back to one source page per sheet.
SOURCE_PAGE_MIN_SPACE = 120.0

#: How much of a word's box, top and bottom, is treated as empty line height
#: rather than letters when choosing where a page break falls.
WORD_BOX_INSET = 0.25

#: The breathing space left between one source page's content and the next
#: when the two share a sheet.
SOURCE_PAGE_GAP = 18.0

# ------------------------------------------------------------ redaction ----

# Deliberately anchored on unambiguous contact formats. Anything looser starts
# eating dates, salary figures and postcodes off real CVs.
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

#: Professional and social profile sites. Any address on one of these is the
#: candidate's own profile, so it goes - and so does the icon beside it.
_SOCIAL_SITES = (
    r"linkedin|github|gitlab|bitbucket|behance|dribbble|medium|substack|hashnode"
    r"|twitter|x|instagram|facebook|fb|youtube|threads|tiktok|quora|reddit"
    r"|stackoverflow|kaggle|leetcode|hackerrank|codechef|codeforces|topcoder"
    r"|geeksforgeeks|researchgate|orcid|wellfound|angel|topmate|peerlist|unstop"
    r"|artstation|linktr|dev|t|wa|scholar\.google"
)
_SOCIAL_TLDS = r"(?:com|net|org|io|co|in|me|to|ee|ai|dev)"

URL_RE = re.compile(
    r"(?:https?://|www\.)[^\s|]+"
    rf"|(?<![\w.-])(?:[A-Za-z0-9-]+\.)?(?:{_SOCIAL_SITES})\.{_SOCIAL_TLDS}/[^\s|]+",
    re.IGNORECASE,
)

#: The name of a profile site written as a word - "LinkedIn", "GitHub",
#: "Stack Overflow". Too ordinary to remove wherever it appears ("GitHub" is
#: also a skill), so it only goes as the text of a profile link, after a
#: "LinkedIn:" style label, or as an item of its own in a separated header row
#: ("LinkedIn | GitHub").
_SOCIAL_WORDS = (
    r"linked\s*in|git\s*hub|git\s*lab|bit\s*bucket|behance|dribbble|medium"
    r"|substack|hashnode|twitter|x|instagram|facebook|youtube|threads"
    r"|stack\s*overflow|kaggle|leet\s*code|hacker\s*rank|code\s*chef"
    r"|code\s*forces|researchgate|orcid|google\s*scholar|wellfound|angel\s*list"
    r"|topmate|peerlist|unstop|artstation|linktree"
)
_SOCIAL_LABEL = rf"(?:my\s+)?(?:{_SOCIAL_WORDS}|portfolio|website|blog)(?:\s*(?:profile|page|id|url|link))?"
_SOCIAL_EDGE = r"[\s|•·●▪:\-–—]*"
SOCIAL_WORD_RE = re.compile(rf"{_SOCIAL_EDGE}{_SOCIAL_LABEL}{_SOCIAL_EDGE}", re.IGNORECASE)

#: A site name standing alone between separators, or alone on its line.
#: "Jira GitHub Slack" is a list of skills, so a single space either side does
#: not count as a separator.
SOCIAL_ITEM_RE = re.compile(
    rf"(?:^|(?<=[|•·●▪])|(?<=\s\s))\s*{_SOCIAL_LABEL}(?=\s*[|•·●▪]|\s{{2,}}|\s*$)",
    re.IGNORECASE,
)

#: "LinkedIn: rishi-surana", "GitHub ID: rishis" - a profile handle with the
#: site named in front of it. The colon is required, so "GitHub - CI/CD" in a
#: skills line is left alone.
SOCIAL_HANDLE_RE = re.compile(
    rf"\b(?:{_SOCIAL_WORDS})\s*(?:profile|id|handle|url|username)?\s*:\s*@?[\w./-]*\w",
    re.IGNORECASE,
)

#: A personal site written out bare, with no http:// or www. Kept to shapes a
#: skill, degree or employer name doesn't take ("B.Tech", "Node.js",
#: "ASP.NET", "Amazon.com"): an address of three or more parts
#: (ishita-product.example.com, name.github.io), a domain with a path
#: (behance.net/ishita), or a personal-site ending (.me, .dev, .site ...).
#:
#: The first two shapes must end in a real web ending, and a lone capital letter
#: before it marks initials or a degree rather than an address: firm names
#: ("M.K.Choudhari", "M.K.Co"), people ("S.K.Gupta") and degrees ("B.Tech/B.E",
#: "B.Sc.IT", "M.Com/MBA") are written with dots and no spaces too.
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
_WEB_ENDINGS = (
    r"(?:com|net|org|edu|gov|info|biz|in|co|io|ai|me|dev|app|site|xyz|online|tech"
    r"|store|blog|cloud|live|page|design|studio|art|link|bio|portfolio"
    r"|uk|us|ca|au|nz|sg|ae|de|fr|eu|ly|gg|sh|to|tv|cc|ee)"
)
_NOT_INITIALS = r"(?-i:(?!(?:[A-Za-z0-9-]+\.)*[A-Z]\.))"
BARE_SITE_RE = re.compile(
    rf"(?<![@\w.-]){_NOT_INITIALS}{_LABEL}(?:\.{_LABEL})+\.{_WEB_ENDINGS}(?:/[^\s|,;]*)?(?![\w@-])"
    rf"|(?<![@\w.-]){_NOT_INITIALS}{_LABEL}\.{_WEB_ENDINGS}/[^\s|,;]+"
    rf"|(?<![@\w.-]){_LABEL}\.(?:me|dev|site|xyz|design|page|online|portfolio|studio|art|link|bio)\b(?:/[^\s|,;]*)?",
    re.IGNORECASE,
)

#: A country's own second-level domain ("amazon.co.uk") - an employer, not a
#: personal site, unless it has a path.
_COUNTRY_DOMAIN_RE = re.compile(
    r"^[^./]+\.(?:co|com|org|net|ac|gov|edu)\.[A-Za-z]{2}$", re.IGNORECASE
)

#: "Portfolio: ishitadesigns.com" - the label goes with the address it
#: introduces. The address has to look like one, so "Portfolio: 12 projects"
#: is left alone.
LABELLED_SITE_RE = re.compile(
    r"(?:(?:professional|personal|online|my)\s+)?"
    r"(?:portfolio|website|web\s*site|personal\s*(?:web\s*)?site|blog|web)"
    r"\s*[:\-–—]\s*(?:https?://)?[^\s|,;]*[A-Za-z0-9]\.[A-Za-z]{2,}[^\s|,;]*",
    re.IGNORECASE,
)


def _url_spans(text: str) -> list[tuple[int, int]]:
    """Where web profiles and personal sites sit in a line of text."""
    spans = [m.span() for m in URL_RE.finditer(text)]
    spans += [m.span() for m in LABELLED_SITE_RE.finditer(text)]
    spans += [
        m.span()
        for m in BARE_SITE_RE.finditer(text)
        if not _COUNTRY_DOMAIN_RE.match(m.group(0))
    ]
    # The patterns overlap ("Portfolio: x.example.com" is also a bare site):
    # merge them so each address is removed and reported once.
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _social_spans(text: str, header: bool, contact_row: bool) -> list[tuple[int, int]]:
    """
    Labelled profile handles anywhere, and bare site names on a header row.

    A bare name only goes on a row that is clearly contact details - one that
    also holds an email, phone or address, or holds nothing but site names -
    so "Git | GitHub | Docker" near the top of the page keeps its "GitHub".
    """
    spans = [m.span() for m in SOCIAL_HANDLE_RE.finditer(text)]
    if header:
        items = [m.span() for m in SOCIAL_ITEM_RE.finditer(text) if m.group().strip()]
        rest = "".join(
            ch for i, ch in enumerate(text) if not any(s <= i < e for s, e in items)
        )
        if items and (contact_row or not any(ch.isalnum() for ch in rest)):
            spans += items
    return spans

#: A phone number with some digits hidden: a run of x's / stars right beside a
#: digit, e.g. "94xxx45xxx" or "+91 98XXX XXX12" (not "2019-2020 xx").
MASKED_PHONE_RE = re.compile(
    r"(?<![\w@])(?:\+\d{1,3}[\s.\-]?)?"
    r"(?=[\dxX*\s.\-]*(?:\d[xX*]{2,}|[xX*]{2,}\d))"
    r"[\dxX*][\dxX*\s.\-]{7,16}[\dxX*](?![\w@])"
)

# A phone number is only accepted once the digit count lands in a plausible
# range (see _phone_spans), which is what keeps "2012 - 2016" out of the net.
PHONE_RE = re.compile(
    r"(?:\+\d{1,3}[\s.\-]?)?"
    r"(?:\(\d{1,5}\)[\s.\-]?)?"
    r"\d[\d\s.\-]{7,16}\d"
)

#: A country or area code written just before the number, in brackets or with a +.
COUNTRY_CODE_RE = re.compile(r"(?:[(\[]\s*\+?\s*\d{1,5}\s*[)\]]|\+\s*\d{1,3})[\s.\-/]*$")

PHONE_LABEL_RE = re.compile(
    r"\b(?:tel|telephone|phone|mob|mobile|cell|contact|whatsapp|ph|alt|alternate"
    r"|landline|direct|fax)\b[\s.:#]*",
    re.IGNORECASE,
)
EMAIL_LABEL_RE = re.compile(r"\b(?:e-?mail|mail)\b[\s.:]*", re.IGNORECASE)

#: What may sit between a contact label and the detail it introduces:
#: punctuation and short qualifiers, as in "Contact No (M):", "Email : -" or
#: "Mobile (Work) -". Each qualifier has to end at a non-letter, so a label
#: followed by ordinary prose ("Contact me at the office for ...") does not
#: match and the sentence is left alone.
_LABEL_GAP = r"[\s.:;,#()\[\]<>/|\-–—]"
LABEL_FILLER_RE = re.compile(
    rf"{_LABEL_GAP}*"
    rf"(?:(?:nos?|number|num|id|mob|mobile|cell|phone|tel|off|office|res"
    rf"|residence|work|home|personal|primary|alt|alternate|[a-z])"
    rf"(?={_LABEL_GAP}|$){_LABEL_GAP}*)*$",
    re.IGNORECASE,
)

#: A section heading that only introduces contact details. Once the details
#: underneath are gone the heading is left pointing at nothing, so it goes too.
#: Matched against a whole line, so "Contact" as a heading goes while
#: "contact" inside a sentence stays.
#:
#: "Personal Details" is deliberately absent: that heading also introduces the
#: date of birth and languages, which stay, so removing it would orphan them.
CONTACT_HEADING_RE = re.compile(
    r"^[\s|•·\-–—]*"
    r"(?:contact(?:\s*(?:details|info|information|me|us|nos?\.?|numbers?))?"
    r"|(?:phone|mobile|mob|cell|tel|telephone|whatsapp)\s*(?:nos?\.?|numbers?)"
    r"|e-?mail\s*(?:id|address)"
    r"|get\s*in\s*touch|reach\s*me|how\s*to\s*reach\s*me"
    r"|(?:current|present|permanent|residential|home|postal|mailing)?\s*"
    r"(?:address|location))"
    r"[\s:|•·\-–—]*$",
    re.IGNORECASE,
)

#: A contact heading that labels an address rather than a way of reaching the
#: candidate. When the area and city beside it survive, it still labels them.
ADDRESS_HEADING_RE = re.compile(r"(?:address|location)[\s:|•·\-–—]*$", re.IGNORECASE)

#: A bare label such as "Mobile" or "Email". Too ordinary a word to remove on
#: its own - "Mobile" is also a skill - so it only goes when the detail it
#: labelled, on the same row, has just been removed.
BARE_CONTACT_LABEL_RE = re.compile(
    r"^[\s|•·\-–—]*"
    r"(?:e-?mail|phone|mobile|mob|cell|tel|telephone|whatsapp|linkedin"
    r"|portfolio|website|web\s*site|blog)"
    r"[\s:|•·\-–—]*$",
    re.IGNORECASE,
)


#: "Add.:", the short way of writing "Address:". The punctuation is required,
#: and it has to be the whole line, so the word "add" in a sentence is safe.
SHORT_ADDRESS_LABEL_RE = re.compile(r"^[\s|•·\-–—]*addr?\s*[.:][\s.:|•·\-–—]*$", re.IGNORECASE)


# ------------------------------------------------------------- location ----

#: Personal location details are taken out of the CV's header block only - the
#: top slice of page 1, where a candidate's address and city normally sit.
#: Cities mentioned further down are almost always employer locations
#: ("Global Marketing Director | London, UK"), and deleting those would gut
#: the work history. Flip REDACT_LOCATIONS_EVERYWHERE to strip those too.
HEADER_REGION_RATIO = 0.25
REDACT_LOCATIONS_EVERYWHERE = False

#: Off by default: area, city and state stay on the CV. Everything else on an
#: address line goes. Turn this on to strip place names as well.
REDACT_CITY_AND_AREA = False

#: Words that only ever turn up in an address. A piece carrying one of these is
#: treated as part of the building without further evidence.
#:
#: Note "nagar", "colony", "layout" and the like are absent: those name an
#: area, not a street, so they stay on the CV.
ADDRESS_STRONG_RE = re.compile(
    r"\b(?:flats?|apt|apartments?|h\.?\s*no\.?|house\s*no\.?|door\s*no\.?"
    r"|plot\s*no\.?|survey\s*no\.?|khasra|pin\s*code|pincode|p\.?o\.?\s*box"
    r"|post\s*box)\b",
    re.IGNORECASE,
)

#: Words that name a street or a building but also occur in ordinary CV prose,
#: so they only count when a number sits beside them: "12 Oakwood Road" is an
#: address, "experience building scalable systems" is not.
#:
#: "building", "house", "cross", "court" and "plot" are deliberately absent
#: even from this list - "hands-on experience building...", "in-house team",
#: "cross-functional", "plot the roadmap" are all normal CV language, and a
#: number nearby is not rare enough to save them.
ADDRESS_WEAK_RE = re.compile(
    r"\b(?:streets?|st|roads?|rd|lanes?|ln|avenues?|ave|marg|gali|galli"
    r"|towers?|villas?|residency|society|bldg|block|floor|nivas|bhavan)\b"
    # Run straight onto the building name, as in "AagamNavkarBldg". Case
    # sensitive, so only a capital after a lower-case letter counts.
    r"|(?-i:(?<=[a-z])(?:Bldg|Road|Rd|Marg|Lane|Towers?|Villas?|Residency"
    r"|Society|Apartments?|Nivas|Bhavan)\b)",
    re.IGNORECASE,
)

#: Words a housing society's name ends in: "Royal Heights", "Samrat Green City".
#: Read only on a line already known to be the candidate's address (or beside
#: their phone and email), as "Park" and "Homes" are ordinary words elsewhere.
#: "City" counts only in a society's style of name, so "Surat City" stays.
SOCIETY_RE = re.compile(
    r"\b(?:heights?|parks?|enclave|greens|homes|gardens?|residences?|complex"
    r"|bungalows?|bunglows?|row\s*houses?|mansions?|palace|niwas|bhawan|bhuvan"
    r"|sadan|kutir|chawl|c\.?h\.?s\.?|soci?|socy|sct"
    r"|(?:green|royal|golden|silver|crystal|pearl|galaxy)\s+city)(?!\w)",
    re.IGNORECASE,
)

#: Areas whose names end in one of those words. They are where the candidate
#: lives, not the society, so they stay. Add to this list when a CV loses one.
#: "Green Park" is the Delhi area only when no name comes before it.
AREA_NAMED_LIKE_SOCIETY_RE = re.compile(
    r"\b(?:(?:koregaon|shivaji|raja|chittaranjan|c\.?\s?r\.?|jodhpur|bhakti|rajendra"
    r"|mansarovar|jeevan|arjun|uday|ashok|deshbandhu|nehru|knowledge|tech|technology"
    r"|i\.?t\.?|software|business|industrial|science|(?<![A-Za-z]\s)green)\s+park"
    r"|(?:safdarjung|vasant|mahavir|sarvodaya|panchsheel|hauz\s+khas|shivalik"
    r"|gulmohar|press|greater\s+kailash|ashoka|rajdhani|palam)\s+enclave"
    r"|(?:rajouri|tagore|dilshad|shalimar)\s+garden"
    r"|(?:bandra\s+kurla|lokhandwala)\s+complex)\b",
    re.IGNORECASE,
)

#: What follows a building's name and still belongs to it: "Royal Heights Wing
#: A". Anything else after the name is the area, as in "Royal Heights Vesu".
BUILDING_TAIL_RE = re.compile(
    r"\d|\b(?:near|nr|opp|opposite|behind|beside|next|wing|phase|part|gate|side"
    r"|building|house|tower|sector|no|number|[a-z]|i{2,3})\b",
    re.IGNORECASE,
)

#: How an address points at a door without naming a street.
ADDRESS_LANDMARK_RE = re.compile(
    r"^(?:(?:near|nr\.?|opp\.?|opposite|behind|beside|next\s+to)\b|b\s*/\s*h\b)", re.IGNORECASE
)

#: An address is written in short pieces. Anything longer is a sentence.
ADDRESS_MAX_WORDS_PER_PIECE = 5
ADDRESS_MAX_WORDS_PER_LINE = 14

#: A bare door or flat number standing as its own comma-separated piece.
DOOR_NUMBER_RE = re.compile(r"^[#no.\s-]*\d+\s*[A-Za-z]?(?:[-/]\s*\d+\s*[A-Za-z]?)?$", re.IGNORECASE)

#: A wing or block letter joined to the flat number: "E-202", "B/1204". At
#: least two digits, so a visa class such as "H-1B" or "F-1" is not taken.
WING_DOOR_NUMBER_RE = re.compile(r"^[:\s]*[A-Za-z]\s*[-/]\s*(\d{2,})\s*[A-Za-z]?$")

#: A comma between two digits groups a number ("1,25,000") rather than
#: separating two pieces of an address.
PIECE_SPLIT_RE = re.compile(r"(?<!\d),|,(?!\d)")


def _pieces(text: str) -> list[str]:
    """The comma-separated pieces of a line, leaving grouped numbers whole."""
    return PIECE_SPLIT_RE.split(text)

#: A full UK postcode narrows to a handful of houses, so it goes.
UK_POSTCODE_RE = re.compile(r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b", re.IGNORECASE)

#: An Indian PIN or a similar 6-digit postal code. A detail of where the
#: candidate lives rather than the name of the city, so it goes with the rest
#: of the address - but only on a line already established as one, since six
#: digits on their own are just as likely to be a salary figure.
PIN_CODE_RE = re.compile(r"\b\d{6}\b")

#: The same PIN typed with a space, "395 007". The shape of an ordinary number
#: too, so where it sits has to say PIN as well (see _spaced_pin_spans).
SPACED_PIN_RE = re.compile(r"(?<![\d,.])[1-9]\d{2} \d{3}(?![\d,.]\d|\d)")
SPACED_PIN_LEAD_RE = re.compile(r"(?:^|[,:\-–—]|\bpin)\s*$", re.IGNORECASE)

#: A label that announces a location: "Address:", "Current Location -",
#: "Permanent Address". A line opening with one is an address beyond doubt,
#: wherever on the CV it sits, so everything but the place name comes off it.
ADDRESS_LABEL_RE = re.compile(
    r"^[\s|•·\-–—]*"
    r"(?:(?:current|present|permanent|residential|residence|home|local"
    r"|correspondence|mailing|postal)\s+)?"
    r"(?:address(?:es)?|addr|locations?|residence|residing\s+at|based\s+(?:in|at)"
    r"|house\s+address|city)"
    r"\b[\s.:\-–—|]*",
    re.IGNORECASE,
)

_PLACES = """
india bengaluru bangalore mumbai bombay delhi new-delhi noida gurgaon gurugram
hyderabad chennai madras kolkata calcutta pune ahmedabad surat jaipur lucknow
kanpur nagpur indore thane bhopal visakhapatnam patna vadodara ghaziabad
ludhiana agra nashik faridabad meerut rajkot varanasi srinagar aurangabad
dhanbad amritsar navi-mumbai allahabad prayagraj ranchi howrah coimbatore
jabalpur gwalior vijayawada jodhpur madurai raipur kota chandigarh guwahati
solapur mysore mysuru trivandrum thiruvananthapuram kochi cochin ernakulam
bharuch ankleshwar navsari valsad vapi bardoli vyara silvassa daman diu anand
nadiad gandhinagar mehsana bhavnagar jamnagar junagadh bhuj gandhidham morbi
porbandar palanpur godhra dahod surendranagar amreli botad himmatnagar
kalyan dombivli vasai virar panvel ulhasnagar bhiwandi kolhapur sangli satara
ahmednagar jalgaon dhule akola amravati latur nanded ratnagiri
ujjain sagar ratlam satna rewa bikaner ajmer alwar bhilwara sikar pali
gorakhpur bareilly aligarh moradabad jhansi mathura saharanpur
bhilai bilaspur durg cuttack rourkela jamshedpur bokaro gaya muzaffarpur
hubli belgaum belagavi mangalore mangaluru udupi davangere
guntur nellore kurnool rajahmundry kakinada nizamabad karimnagar
tiruchirappalli trichy vellore erode tiruppur thrissur kozhikode calicut kannur
kollam kottayam palakkad puducherry pondicherry jalandhar patiala bathinda
mohali panchkula ambala karnal panipat sonipat rohtak hisar siliguri durgapur
asansol haridwar roorkee haldwani
bhubaneswar dehradun goa panaji shimla jammu udaipur tirupati salem warangal
karnataka maharashtra gujarat rajasthan punjab haryana kerala telangana odisha
bihar jharkhand assam uttarakhand chhattisgarh sikkim manipur meghalaya
tripura nagaland mizoram uttar-pradesh madhya-pradesh tamil-nadu west-bengal
andhra-pradesh himachal-pradesh arunachal-pradesh
london manchester birmingham leeds glasgow liverpool bristol sheffield
edinburgh cardiff belfast oxford cambridge brighton nottingham
newcastle southampton leicester coventry
new-york brooklyn manhattan boston chicago houston dallas austin
philadelphia phoenix denver seattle portland atlanta miami orlando detroit
minneapolis charlotte nashville baltimore washington los-angeles san-francisco
san-jose san-diego las-vegas
toronto vancouver montreal ottawa calgary sydney melbourne brisbane perth
adelaide auckland wellington singapore dubai abu-dhabi sharjah doha riyadh
jeddah kuwait manama muscat
paris berlin munich hamburg frankfurt amsterdam rotterdam brussels madrid
barcelona lisbon rome milan vienna zurich geneva stockholm oslo copenhagen
helsinki dublin warsaw prague budapest athens istanbul moscow
tokyo osaka seoul beijing shanghai shenzhen guangzhou hong-kong taipei bangkok
jakarta manila kuala-lumpur colombo kathmandu dhaka karachi lahore islamabad
johannesburg cape-town nairobi lagos cairo casablanca
usa u-s-a uk u-k uae england scotland wales ireland france germany spain italy
netherlands belgium switzerland sweden norway denmark finland poland portugal
greece turkey russia china japan korea singapore malaysia thailand vietnam
indonesia philippines australia canada mexico brazil argentina chile
ny nj tx fl il oh ga nc mi wa az va md tn mo wi mn sc ky
"""

#: Two-letter state codes and ordinary English words ("in", "reading") are
#: deliberately absent: matched on a header line they would eat normal prose.
#: Multi-word places are stored hyphenated above; the pattern accepts either a
#: space or a hyphen between the parts.
PLACE_RE = re.compile(
    r"\b(?:"
    + "|".join(
        sorted(
            (place.replace("-", r"[\s-]") for place in _PLACES.split()),
            key=len,
            reverse=True,
        )
    )
    + r")\b",
    re.IGNORECASE,
)

PHONE_MIN_DIGITS = 9
PHONE_MAX_DIGITS = 15

#: Separator glyphs swallowed alongside a hit so a redacted contact line does
#: not end up as a row of orphaned bullets.
SEPARATORS = set(" \t|•·∙●◦-–—/,;")

CATEGORY_LABELS = {
    "email": "Email addresses",
    "phone": "Phone numbers",
    "id": "ID numbers",
    "url": "LinkedIn / web profiles / personal sites",
    "location": "Address / location",
    "heading": "Contact headings",
    "photo": "Photo",
}


@dataclass
class RedactionReport:
    """What was taken off the CV, so the recruiter can sanity-check it."""

    removed: dict[str, list[str]] = field(default_factory=dict)
    pages_without_text: list[int] = field(default_factory=list)
    page_count: int = 0
    #: Paper colour per page, reused so the logo band matches the CV stock.
    page_backgrounds: list[tuple[float, float, float]] = field(default_factory=list)
    #: True when the recruiter note was too long for the box and got cut.
    note_truncated: bool = False

    def add(self, category: str, text: str) -> None:
        bucket = self.removed.setdefault(category, [])
        cleaned = text.strip().strip("".join(SEPARATORS))
        if cleaned and cleaned not in bucket:
            bucket.append(cleaned)

    #: Pages where text inside a picture was read and searched.
    pages_read_from_pictures: list[int] = field(default_factory=list)

    @property
    def total(self) -> int:
        return sum(len(v) for v in self.removed.values())

    @property
    def looks_scanned(self) -> bool:
        """True when the CV has no usable text layer to redact."""
        return self.page_count > 0 and len(self.pages_without_text) == self.page_count

    def summary_lines(self) -> list[str]:
        return [
            f"{CATEGORY_LABELS.get(cat, cat)}: {', '.join(items)}"
            for cat, items in self.removed.items()
            if items
        ]


def _sample(pix: pymupdf.Pixmap, points: Iterable[tuple[int, int]]) -> tuple[float, float, float] | None:
    """
    Modal colour of the given pixels, quantised so anti-aliasing groups up.

    The exact colour is returned, not the rounded one: white rounded down to
    252 left faint grey patches on the page.
    """
    counts: Counter = Counter()
    exact: dict[tuple[int, int, int], Counter] = {}
    n = pix.n
    samples = pix.samples  # read once: every use of it copies the whole picture
    for x, y in points:
        if 0 <= x < pix.width and 0 <= y < pix.height:
            idx = (y * pix.width + x) * n
            colour = (samples[idx], samples[idx + 1], samples[idx + 2])
            group = (colour[0] & 0xFC, colour[1] & 0xFC, colour[2] & 0xFC)
            counts[group] += 1
            exact.setdefault(group, Counter())[colour] += 1
    if not counts:
        return None
    r, g, b = exact[counts.most_common(1)[0][0]].most_common(1)[0][0]
    return (r / 255, g / 255, b / 255)


def _page_background(pix: pymupdf.Pixmap) -> tuple[float, float, float]:
    """
    The page's dominant background colour.

    Plenty of CVs sit on cream or grey stock. Filling redactions - or the logo
    band - with pure white on one of those leaves obvious bright patches.
    """
    w, h = pix.width, pix.height
    margin = max(2, min(w, h) // 40)
    points = [(x, y) for x in range(0, w, 3) for y in (margin, h - margin)]
    points += [(x, y) for y in range(0, h, 3) for x in (margin, w - margin)]
    return _sample(pix, points) or WHITE


def _rect_background(
    pix: pymupdf.Pixmap, rect: pymupdf.Rect, fallback: tuple[float, float, float]
) -> tuple[float, float, float]:
    """Colour of the paper immediately around a redaction target."""
    pad = 3
    x0, y0 = int(rect.x0), int(rect.y0)
    x1, y1 = int(rect.x1), int(rect.y1)
    points = [(x, y0 - pad) for x in range(x0, x1, 2)]
    points += [(x, y1 + pad) for x in range(x0, x1, 2)]
    points += [(x0 - pad, y) for y in range(y0, y1, 2)]
    points += [(x1 + pad, y) for y in range(y0, y1, 2)]
    return _sample(pix, points) or fallback


def _phone_spans(text: str) -> Iterable[tuple[int, int]]:
    """Yield phone-number spans, filtered down to realistic digit counts."""
    for match in PHONE_RE.finditer(text):
        digits = sum(ch.isdigit() for ch in match.group())
        # "2019 2020 2021" is a run of years, not a number to ring.
        if all(YEAR_RE.match(group) for group in re.split(r"[\s.\-]+", match.group())):
            continue
        if PHONE_MIN_DIGITS <= digits <= PHONE_MAX_DIGITS:
            # "(+91) 98250 12345": the bracketed country code is part of it.
            code = COUNTRY_CODE_RE.search(text, 0, match.start())
            yield (code.start() if code else match.start()), match.end()
    # A number partly hidden with x's or stars ("94xxx45xxx") still goes.
    for match in MASKED_PHONE_RE.finditer(text):
        shown = re.sub(r"[\s.\-()+]", "", match.group())
        if PHONE_MIN_DIGITS <= len(shown) <= PHONE_MAX_DIGITS and sum(ch.isdigit() for ch in shown) >= 2:
            yield match.span()


def _widen(text: str, start: int, end: int) -> tuple[int, int]:
    """Grow a span outwards over separator characters and contact labels."""
    while end < len(text) and text[end] in SEPARATORS:
        end += 1
    while start > 0 and text[start - 1] in SEPARATORS:
        start -= 1
    prefix = text[:start]
    for label in (PHONE_LABEL_RE, EMAIL_LABEL_RE):
        for match in label.finditer(prefix):
            # The label counts when only punctuation and short qualifiers sit
            # between it and the detail, so "Contact No (M): +91..." goes whole
            # rather than leaving "Contact No (M):" pointing at nothing.
            if LABEL_FILLER_RE.match(prefix, match.end()):
                start = match.start()
                break

    # Punctuation left stranded at either end of the line goes too, so taking
    # the postcode off "Ahmedabad-380001." does not leave a full stop adrift.
    if not any(ch.isalnum() for ch in text[end:]):
        end = len(text)
    if not any(ch.isalnum() for ch in text[:start]):
        start = 0
    return start, end


#: A gap between two characters wider than this share of their height is read
#: as a word break. PDFs routinely space words by moving the cursor rather than
#: by writing a space character.
CHAR_WORD_GAP_RATIO = 0.25


def _line_groups(page: pymupdf.Page) -> Iterable[tuple[str, list[tuple[int, int, pymupdf.Rect]]]]:
    """
    Rebuild each visual line as a single string, character by character.

    Contact details are routinely split across several "words" ("+44", "20",
    "7946", "0912"), so matching word-by-word misses most phone numbers. This
    yields the joined line text plus a char-offset -> rect map.

    Built from individual characters rather than from whole words so that a
    match covering part of a word redacts only that part. "Ahmedabad-380001" is
    one word to the PDF, and taking the postcode off it must not take the city
    with it. Word breaks are inferred from the spacing where the PDF has no
    space character of its own.
    """
    try:
        blocks = page.get_text("rawdict").get("blocks", [])
    except Exception:  # a damaged text layer yields nothing to redact
        return

    for block in blocks:
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            text_bits: list[str] = []
            spans: list[tuple[int, int, pymupdf.Rect]] = []
            cursor = 0
            previous: pymupdf.Rect | None = None
            for span in line.get("spans", []):
                for char in span.get("chars", []):
                    rect = pymupdf.Rect(char["bbox"])
                    letter = char.get("c", "")
                    if (
                        previous is not None
                        and not letter.isspace()
                        and not text_bits[-1].isspace()
                        and rect.x0 - previous.x1
                        > max(1.0, previous.height * CHAR_WORD_GAP_RATIO)
                    ):
                        # The gap itself becomes the space's rectangle, so a
                        # redaction spanning it covers the whole run of text.
                        spans.append(
                            (
                                cursor,
                                cursor + 1,
                                pymupdf.Rect(previous.x1, rect.y0, rect.x0, rect.y1),
                            )
                        )
                        text_bits.append(" ")
                        cursor += 1
                    spans.append((cursor, cursor + 1, rect))
                    text_bits.append(letter)
                    cursor += 1
                    previous = rect
            text = "".join(text_bits)
            if text.strip():
                yield text, spans


PageLine = "tuple[str, list[tuple[int, int, pymupdf.Rect]]]"


def _join_spread_rows(page_lines: list) -> list:
    """
    Put a justified line back together.

    "SPORTS   GROUND   LAKHAN," stretched to the column's width comes out of the
    PDF as three lines. Joined only when the pieces start and end exactly where
    the line above or below them does, so table cells are left as they are.
    """
    boxes = _line_boxes(page_lines)
    order = sorted((i for i, b in enumerate(boxes) if b is not None), key=lambda i: (round(boxes[i].y0), boxes[i].x0))
    joined: dict[int, list[int]] = {}
    used: set[int] = set()
    for i in order:
        if i in used or len(page_lines[i][0].split()) > 2:
            continue
        row = [i]
        for j in order:
            last = boxes[row[-1]]
            if (
                j not in used and j not in row and boxes[j].x0 >= last.x1 - 1
                and abs(boxes[j].y0 - last.y0) < 1.5 and abs(boxes[j].y1 - last.y1) < 1.5
                and boxes[j].x0 - last.x1 <= 5 * last.height and len(page_lines[j][0].split()) <= 2
            ):
                row.append(j)
        if len(row) < 2 or sum(len(page_lines[j][0].split()) for j in row) > 7:
            continue
        left, right, box = boxes[row[0]].x0, boxes[row[-1]].x1, boxes[i]
        if any(
            n not in row and other is not None and len(page_lines[n][0].split()) >= 3
            and abs(other.x0 - left) < 3 and abs(other.x1 - right) < 4
            and max(other.y0 - box.y1, box.y0 - other.y1) <= box.height * 0.6
            for n, other in enumerate(boxes)
        ):
            joined[i] = row
            used.update(row)
    if not joined:
        return page_lines
    result = []
    for i, line in enumerate(page_lines):
        if i in joined:
            text, spans = "", []
            for j in joined[i]:
                if text and not text[-1].isspace():
                    gap = pymupdf.Rect(spans[-1][2].x1, boxes[j].y0, boxes[j].x0, boxes[j].y1)
                    spans.append((len(text), len(text) + 1, gap))
                    text += " "
                spans += [(s + len(text), e + len(text), r) for s, e, r in page_lines[j][1]]
                text += page_lines[j][0]
            result.append((text, spans))
        elif i not in used:
            result.append(line)
    return result


# ----------------------------------------------------- text in pictures ----

#: Smallest picture worth reading, in points, and the sharpness it is read at.
PICTURE_MIN_WIDTH = 60.0
PICTURE_MIN_HEIGHT = 9.0
PICTURE_READ_DPI = 300
PICTURE_MAX_PIXELS = 9_000_000


@dataclass
class _Picture:
    """A picture on the page, as it looks on white paper."""

    xref: int
    mask: int
    rect: pymupdf.Rect
    sheet: pymupdf.Document  # one page holding only this picture
    lines: list = field(default_factory=list)


def _digits_read_as_letters(text: str) -> str:
    """"9825O l2345" as "98250 12345": the reader confuses these in numbers."""
    swap = str.maketrans("OoQlI|SB", "00011158")

    def mend(match: "re.Match[str]") -> str:
        piece = match.group()
        return piece.translate(swap) if sum(ch.isdigit() for ch in piece) >= 7 else piece

    return re.sub(r"(?<![A-Za-z@.])[+\dOoQlI|SB][\dOoQlI|SB\s\-]{7,}[\dOoQlI|SB](?![A-Za-z@])", mend, text)


#: An email as the reader may give it, with a stray space or a wrong "@".
PICTURE_EMAIL_RE = re.compile(
    r"[\w.%+-]+\s?[@©®]\s?[\w-]+(?:\s?\.\s?[\w-]+)+"
    r"|(?=\S*[A-Za-z]{2})(?=(?:\S*\w){5})\S*@\S*"
    r"|\S*(?:gmail|yahoo|hotmail|outlook|rediffmail|icloud)\s?[.,]\s?\w+",
    re.IGNORECASE,
)


def _read_pictures(page: pymupdf.Page) -> list[_Picture]:
    """
    The page's pictures with the lines of text found in each.

    Some CVs carry their whole heading - photo, name, email and phone - as one
    picture, and a scan is a picture altogether. Nothing in the PDF's text
    gives those details away, so the picture itself is read.
    """
    found: list[_Picture] = []
    try:
        images = page.get_images(full=True)
    except Exception:
        return found
    for xref, mask in {(image[0], image[1]) for image in images if min(image[2], image[3]) > 1}:
        try:
            placed = page.get_image_rects(xref, transform=True)
        except Exception:
            continue
        for rect, matrix in placed:
            if rect.width < PICTURE_MIN_WIDTH or rect.height < PICTURE_MIN_HEIGHT:
                continue
            if abs(matrix.b) > 0.5 or abs(matrix.c) > 0.5 or matrix.a <= 0 or matrix.d <= 0:
                continue  # turned or mirrored: positions would not match
            try:
                sheet = pymupdf.open()
                paper = sheet.new_page(width=rect.width, height=rect.height)
                pix = _picture_pixels(page.parent, xref, mask)
                paper.insert_image(paper.rect, pixmap=pix, keep_proportion=False)
                picture = _Picture(xref, mask, pymupdf.Rect(rect), sheet)
                found.append(picture)
                zoom = PICTURE_READ_DPI / 72
                zoom = min(zoom, (PICTURE_MAX_PIXELS / (rect.width * rect.height)) ** 0.5)
                view = paper.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
                read = pymupdf.open("pdf", view.pdfocr_tobytes(language="eng", tessdata=TESSDATA_DIR))
                across = rect.width / read[0].rect.width
                down = rect.height / read[0].rect.height
                for text, spans in _line_groups(read[0]):
                    picture.lines.append(
                        (
                            _digits_read_as_letters(text),
                            [
                                (s, e, pymupdf.Rect(
                                    rect.x0 + r.x0 * across, rect.y0 + r.y0 * down,
                                    rect.x0 + r.x1 * across, rect.y0 + r.y1 * down,
                                ))
                                for s, e, r in spans
                            ],
                        )
                    )
                read.close()
            except Exception:  # an unreadable picture is left as it is
                continue
    return found


def _picture_pixels(doc: pymupdf.Document, xref: int, mask: int) -> pymupdf.Pixmap:
    """The picture in RGB, with its transparency when it has any."""
    pix = _load_picture(doc, xref)
    if pix.colorspace is None or pix.colorspace.n != 3:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    if mask:
        clear = pymupdf.Pixmap(doc, mask)
        if (clear.width, clear.height) != (pix.width, pix.height):
            clear = pymupdf.Pixmap(clear, pix.width, pix.height, None)
        if pix.alpha:
            pix = pymupdf.Pixmap(pix, 0)
        pix = pymupdf.Pixmap(pix, clear)
    return pix


def _picture_photo(picture: _Picture, page: pymupdf.Page) -> "pymupdf.Rect | None":
    """
    Where the candidate's photo sits inside a larger picture on page 1.

    A solid patch of the size and shape of a photo, set apart by a plain colour
    - the paper, or a sidebar - and holding a photo's many colours. Text is
    never solid.
    """
    if page.number != 0:
        return None
    pix = picture.sheet[0].get_pixmap(alpha=False)
    width, height, n, data = pix.width, pix.height, pix.n, pix.samples
    common = Counter(
        (data[i] & 0xF0, data[i + 1] & 0xF0, data[i + 2] & 0xF0)
        for y in range(0, height, 4)
        for i in range(y * width * n, (y + 1) * width * n, 4 * n)
    )
    seen = sum(common.values())
    for base, count in common.most_common(4):
        if count < seen * 0.04:
            break
        photo = _photo_against(picture, page, pix, [v + 8 for v in base])
        if photo is not None:
            return photo
    return None


def _photo_against(
    picture: _Picture, page: pymupdf.Page, pix: pymupdf.Pixmap, base: list[int]
) -> "pymupdf.Rect | None":
    """The photo, when it stands on this plain colour."""
    width, height, n, data = pix.width, pix.height, pix.n, pix.samples
    cell = 6
    columns, rows = width // cell, height // cell
    solid = set()
    for row in range(rows):
        for column in range(columns):
            ink = 0
            for y in range(row * cell, row * cell + cell, 2):
                for x in range(column * cell, column * cell + cell, 2):
                    i = (y * width + x) * n
                    if abs(data[i] - base[0]) + abs(data[i + 1] - base[1]) + abs(data[i + 2] - base[2]) > 45:
                        ink += 1
            if ink >= 5:  # of nine
                solid.add((column, row))
    while solid:
        queue, patch = [solid.pop()], []
        while queue:
            column, row = queue.pop()
            patch.append((column, row))
            for near in ((column + 1, row), (column - 1, row), (column, row + 1), (column, row - 1)):
                if near in solid:
                    solid.remove(near)
                    queue.append(near)
        x0, x1 = min(c for c, _r in patch), max(c for c, _r in patch) + 1
        y0, y1 = min(r for _c, r in patch), max(r for _c, r in patch) + 1
        wide, tall = (x1 - x0) * cell, (y1 - y0) * cell
        if (
            wide < PHOTO_MIN_SIZE or tall < PHOTO_MIN_SIZE
            or wide > page.rect.width * PHOTO_MAX_WIDTH_RATIO
            or tall > page.rect.height * PHOTO_MAX_HEIGHT_RATIO
            or not PHOTO_ASPECT[0] <= tall / wide <= PHOTO_ASPECT[1]
            or picture.rect.y0 + y0 * cell > page.rect.height * PHOTO_TOP_RATIO
            or len(patch) < 0.55 * (x1 - x0) * (y1 - y0)
        ):
            continue
        colours = {
            (data[i] & 0xF0, data[i + 1] & 0xF0, data[i + 2] & 0xF0)
            for y in range(y0 * cell, y1 * cell)
            for i in range((y * width + x0 * cell) * n, (y * width + x1 * cell) * n, n)
        }
        if len(colours) >= PHOTO_MIN_COLOURS:
            return pymupdf.Rect(
                picture.rect.x0 + x0 * cell - cell, picture.rect.y0 + y0 * cell - cell,
                picture.rect.x0 + x1 * cell + cell, picture.rect.y0 + y1 * cell + cell,
            )
    return None


def _grown_over_marks(
    view: pymupdf.Pixmap, box: pymupdf.Rect, keepers: list[pymupdf.Rect], contact: bool
) -> pymupdf.Rect:
    """
    A detail's box in a picture, with the icon before it and the shaded bar
    behind it. Everything is in the picture's own points, one pixel a half.
    """
    n, data, width, height = view.n, view.samples, view.width, view.height

    def pixel(x: int, y: int) -> tuple[int, int, int]:
        i = (y * width + x) * n
        return data[i], data[i + 1], data[i + 2]

    def unlike(a: tuple, b: tuple) -> bool:
        return sum(abs(p - q) for p, q in zip(a, b)) > 60

    x0, y0 = max(0, int(box.x0 * 2)), max(0, int(box.y0 * 2))
    x1, y1 = min(width, int(box.x1 * 2) + 1), min(height, int(box.y1 * 2) + 1)
    if x1 - x0 < 2 or y1 - y0 < 2:
        return box
    tall = y1 - y0
    behind = Counter(pixel(x, y) for x in range(x0, x1, 2) for y in range(y0, y1, 2)).most_common(1)[0][0]
    paper = Counter(pixel(x, y) for x in range(0, width, 7) for y in range(0, height, 7)).most_common(1)[0][0]
    grown = pymupdf.Rect(box)
    if unlike(behind, paper):
        # A heading on a shaded bar: the bar goes with it, if it is only its own.
        a, b, c, d = x0, y0, x1, y1
        limit = 8 * tall
        while a > 0 and x0 - a < limit and not unlike(pixel(a - 1, (y0 + y1) // 2), behind):
            a -= 1
        while c < width and c - x1 < limit and not unlike(pixel(c, (y0 + y1) // 2), behind):
            c += 1
        edge = min(width - 1, a + 2)
        while b > 0 and y0 - b < tall and not unlike(pixel(edge, b - 1), behind):
            b -= 1
        while d < height and d - y1 < tall and not unlike(pixel(edge, d), behind):
            d += 1
        if x0 - a < limit and c - x1 < limit and y0 - b < tall and d - y1 < tall:
            return pymupdf.Rect(a / 2 - 1, b / 2 - 1, c / 2 + 1, d / 2 + 1)
        # Larger than that is a sidebar: its colour is the paper here.

    def inked(x: int) -> bool:
        return any(unlike(pixel(x, y), behind) for y in range(y0 + tall // 4, y1 - tall // 4))

    # The reader's box can miss the top or foot of the letters: reach over the
    # rest of them, as far as a clear row and never into a line that stays.
    def row_inked(y: int) -> bool:
        ink = sum(unlike(pixel(x, y), behind) for x in range(x0, x1))
        return 0 < ink < 0.9 * (x1 - x0)  # inked right across is a rule: stop there

    top, foot = y0, y1
    while top > 0 and y0 - top < 0.7 * tall and row_inked(top):
        top -= 1
    while foot < height - 1 and foot - y1 < 0.7 * tall and row_inked(foot):
        foot += 1
    # No clear row in reach, as beside a tall round icon: about half a line.
    if y0 - top >= 0.7 * tall:
        top = y0 - (tall // 2 if contact else 0)
    if foot - y1 >= 0.7 * tall:
        foot = y1 + (tall // 2 if contact else 0)
    grown.y0 = min(grown.y0, top / 2)
    grown.y1 = max(grown.y1, foot / 2 + 0.5)

    if not contact:
        return grown  # only a phone, email or link has an icon of its own
    x = x0 - 1
    while x > 0 and x0 - x < 5 * tall and not inked(x):
        x -= 1
    right = x
    while x > 0 and right - x < 2 * tall and inked(x):
        x -= 1
    icon = pymupdf.Rect(x / 2, box.y0, right / 2 + 0.5, box.y1)
    clear = x <= 0 or not any(inked(k) for k in range(max(0, x - tall // 2), x))
    if 2 < right - x < 1.8 * tall and clear and not any(icon.intersects(k) for k in keepers):
        grown.x0 = icon.x0 - 1
    return grown


def _erase_in_picture(page: pymupdf.Page, picture: _Picture, boxes: list[pymupdf.Rect]) -> None:
    """Blank parts of a picture in its own pixels, so nothing is left underneath."""
    doc = page.parent
    pix = _load_picture(doc, picture.xref)
    if pix.colorspace is None or pix.colorspace.n != 3 or pix.alpha:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
        if pix.alpha:
            pix = pymupdf.Pixmap(pix, 0)
    clear = _load_picture(doc, picture.mask) if picture.mask else None
    if clear is not None and (clear.width, clear.height) != (pix.width, pix.height):
        clear = pymupdf.Pixmap(clear, pix.width, pix.height, None)
    across, down = pix.width / picture.rect.width, pix.height / picture.rect.height
    # The colours are all chosen before anything is blanked.
    areas = []
    for box in boxes:
        box = box & picture.rect
        if box.is_empty:
            continue
        area = pymupdf.IRect(
            int((box.x0 - picture.rect.x0) * across), int((box.y0 - picture.rect.y0) * down),
            min(pix.width, int((box.x1 - picture.rect.x0) * across) + 1),
            min(pix.height, int((box.y1 - picture.rect.y0) * down) + 1),
        )
        colour = _rect_background(pix, pymupdf.Rect(area), WHITE)
        areas.append((area, tuple(round(v * 255) for v in colour)))
    for area, colour in areas:
        pix.set_rect(area, colour)
        if clear is not None:
            clear.set_rect(area, (0,))
    if clear is not None:
        page.replace_image(picture.xref, pixmap=pymupdf.Pixmap(pix, clear))
    else:
        page.replace_image(picture.xref, stream=pix.tobytes("jpeg", jpg_quality=92))


def _rects_for_span(
    spans: list[tuple[int, int, pymupdf.Rect]], start: int, end: int
) -> list[pymupdf.Rect]:
    hits = [rect for w_start, w_end, rect in spans if w_start < end and w_end > start]
    if not hits:
        return []
    merged = pymupdf.Rect(hits[0])
    for rect in hits[1:]:
        merged |= rect
    return [merged]


#: A year, or a range of them. Identical in shape to a door number, and far
#: more common on a CV: "2021", "2021 - 2023".
YEAR_RE = re.compile(r"^(?:19|20)\d{2}(?:\s*[-–—/]\s*(?:(?:19|20)\d{2}|present))?$", re.IGNORECASE)

#: A month and year, as a job's dates are written: "05/2018", "12-2019".
MONTH_YEAR_RE = re.compile(r"^(?:0?[1-9]|1[0-2])\s*[-/]\s*(?:19|20)\d{2}$")


def _is_door_number(piece: str) -> bool:
    """A bare flat or door number - but not a year, which looks identical."""
    stripped = piece.strip()
    if YEAR_RE.match(stripped) or MONTH_YEAR_RE.match(stripped):
        return False
    wing = WING_DOOR_NUMBER_RE.match(stripped)
    if wing:
        return not YEAR_RE.match(wing.group(1))
    return bool(DOOR_NUMBER_RE.match(stripped))


#: Punctuation around a number in a table cell: ": 12/3,".
_NUMBER_EDGE = " \t.,;:|-–—"
SCORE_RE = re.compile(r"^(\d{1,4})\s*/\s*(\d{1,4})$")


def _has_address_context(text: str) -> bool:
    """
    Whether the line proves it is an address, independent of street words.

    A door number, an unmistakable address word or a postcode is enough. Once
    one is present, "Prestige Towers" or "MG Road" elsewhere on the line can
    be taken at face value without a number beside it.
    """
    if _has_address_words(text):
        return True
    # A number alone on its line proves nothing: in a table every cell is a line
    # of its own, so "301/600" under "Result" would read as a flat. The labels
    # around it decide that one (see _number_labels).
    if _is_lone_number(text):
        return False
    return any(
        _is_door_number(piece.strip())
        and (not _is_score(piece) or ADDRESS_WEAK_RE.search(text))
        for piece in _pieces(text)
    )


def _spaced_pin_spans(text: str) -> list[tuple[int, int]]:
    """
    Where a PIN typed as "395 007" sits on the line.

    It has to close the address - nothing after it but place names - and follow
    a place name, a comma or dash, or the word PIN, so "500 000 units" and
    "budget of 500 000" stay.
    """
    spans = []
    for match in SPACED_PIN_RE.finditer(text):
        before = text[: match.start()].rstrip()
        after = text[match.end() :].strip(" \t.,;)")
        if after and not _is_known_places(after):
            continue
        place = next((m for m in PLACE_RE.finditer(before) if m.end() == len(before)), None)
        if place or SPACED_PIN_LEAD_RE.search(before):
            spans.append(match.span())
    return spans


def _has_address_words(text: str) -> bool:
    """A postcode or an unmistakable address word: proof no label can overturn."""
    if re.search(r"\b\d{6}\b", text) or UK_POSTCODE_RE.search(text) or _spaced_pin_spans(text):
        return True
    return any(ADDRESS_STRONG_RE.search(piece) for piece in _pieces(text))


def _is_lone_number(text: str) -> bool:
    """Whether the line holds a door-number shape and nothing else."""
    return _is_door_number(text.strip(_NUMBER_EDGE))


def _is_score(piece: str) -> bool:
    """Marks out of a round total, "450/500" or "8/10", rather than a door."""
    match = SCORE_RE.match(piece.strip(_NUMBER_EDGE))
    if not match:
        return False
    got, total = int(match.group(1)), int(match.group(2))
    return got <= total and (total in (4, 5, 7, 10) or total % 50 == 0)


def _is_address_piece(piece: str, context: bool = False) -> bool:
    """
    Whether one comma-separated piece names a building or a street.

    Prose is the thing to keep out. A professional summary sitting in the top
    quarter of page 1 is in scope for this check, so "hands-on experience
    building scalable systems" must not read as an address - which is why a
    street word on its own is never enough, and why long pieces are ignored.
    """
    if not piece:
        return False
    if _is_door_number(piece):
        return True
    if len(piece.split()) > ADDRESS_MAX_WORDS_PER_PIECE:
        return False
    if ADDRESS_STRONG_RE.search(piece):
        return True
    if not ADDRESS_WEAK_RE.search(piece):
        return False
    return context or bool(re.search(r"\d", piece))


def _without_postcodes(piece: str) -> str:
    """The piece with any postal code blanked out, for judging what is left.

    "New Delhi - 110017" is a city plus a postcode, not a building. The code is
    redacted separately, so it must not make the whole piece - city and all -
    look like an address detail.
    """
    for start, end in reversed(_spaced_pin_spans(piece)):
        piece = piece[:start] + " " + piece[end:]
    return PIN_CODE_RE.sub(" ", UK_POSTCODE_RE.sub(" ", piece))


def _society_matches(text: str) -> "list[re.Match[str]]":
    """Society words on the line, leaving out areas named like one."""
    areas = [m.span() for m in AREA_NAMED_LIKE_SOCIETY_RE.finditer(text)]
    return [
        m
        for m in SOCIETY_RE.finditer(text)
        if not any(m.start() < end and m.end() > start for start, end in areas)
    ]


def _area_after_building(piece: str) -> int:
    """
    Where the area starts in a piece that runs it straight on from the building,
    as in "Royal Heights Vesu". The piece's length when there is none.
    """
    if ADDRESS_STRONG_RE.search(piece):
        return len(piece)
    matches = list(ADDRESS_WEAK_RE.finditer(piece)) + _society_matches(piece)
    if not matches:
        return len(piece)
    end = max(m.end() for m in matches)
    tail = _without_postcodes(piece[end:]).strip(" \t.,;:|-–—/()")
    if len(tail) < 3 or BUILDING_TAIL_RE.search(tail):
        return len(piece)
    return end


#: A piece ending or starting with one of these is a locality, not a building.
AREA_WORD_RE = re.compile(
    r"^(?:old|new|navi|lower|upper|greater|north|south|east|west)\b"
    r"|(?:nagar|colony|pura?|puram?|wadi|vadi|gaon|gam|gram|vihar|ganj|bazaa?r|chowk|gate|char\s+rasta"
    r"|circle|cross|east|west|north|south|sector|layout|village|taluka|dist|district|estate"
    r"|extension|extn|camp|town|city|patiya|naka|phata|peth|bagh|marg|road)\.?$",
    re.IGNORECASE,
)


def _unnamed_building(text: str) -> "tuple[int, int] | None":
    """
    A building with no word saying so: "Shree Kunj, Lakhanpura, Surat - 395999".

    Read only on a line with a postcode, where the first of two or more
    unfamiliar names before the city is the building and the next the area.
    """
    if not (re.search(r"\b\d{6}\b", text) or _spaced_pin_spans(text)) or _names_a_building(text):
        return None
    pieces = _pieces(text)
    if len(pieces) < 3 or any(_is_door_number(p.strip()) for p in pieces):
        return None
    first = pieces[0].strip(" \t.;:|-–—")
    if len(first.split()) < 2 or AREA_WORD_RE.search(first) or PLACE_RE.search(first):
        return None
    if not _is_area(pieces[0]) or not _is_area(pieces[1]) or PLACE_RE.search(pieces[1]):
        return None
    if not any(PLACE_RE.search(p) for p in pieces[2:]):
        return None
    return len(pieces[0]) - len(pieces[0].lstrip()), len(pieces[0])


def _names_a_building(text: str) -> bool:
    return bool(
        ADDRESS_STRONG_RE.search(text) or ADDRESS_WEAK_RE.search(text) or _society_matches(text)
    )


def _is_area(piece: str) -> bool:
    """Whether a piece coming after the building's name is the area."""
    stripped = piece.strip(" \t.,;:|-–—/()")
    return len(stripped) >= 3 and _names_only_a_place(stripped) and not BUILDING_TAIL_RE.search(stripped)


def _area_on_upper_line(text: str) -> int:
    """
    Where the area starts on an upper line of an address, as in "12, Royal
    Heights, Vesu," above "Surat 395007". The line's length when every piece
    after the building is not plainly an area: then the whole line goes.
    """
    cursor, start = 0, None
    for piece in _pieces(text):
        if _names_a_building(piece):
            area = _area_after_building(piece)
            start = cursor + (area if area < len(piece) else len(piece) + 1)
        cursor += len(piece) + 1
    if start is None:
        # "Opp. Mehta Sports Ground, Lakhanpura, Bharuch," - the city and the area
        # named just before it stay.
        pieces = _pieces(text)
        last = [p.strip(" \t.,;:|-–—/") for p in pieces]
        while last and not last[-1]:
            last.pop()
        if len(last) >= 2 and PLACE_RE.fullmatch(last[-1]):
            keep = len(last) - 1
            if keep >= 2 and _is_area(last[keep - 1]) and not _is_door_number(last[keep - 1]):
                keep -= 1
            start = sum(len(p) + 1 for p in pieces[:keep])
    if start is None or start >= len(text):
        return len(text)
    rest = [piece for piece in _pieces(text[start:]) if piece.strip(" \t.,;:|-–—/")]
    return start if rest and all(_is_area(piece) for piece in rest) else len(text)


def _names_only_a_place(piece: str) -> bool:
    """
    Whether a piece of an address line carries nothing but a place name.

    This is the keep test on a line already known to be an address: the area,
    city, state and country stay, and anything else on the line - door and flat
    numbers, floors, street and building names, postcodes - comes off. Written
    as a keep test rather than a remove test on purpose: on a confirmed address
    line, anything unrecognised is a detail of where the candidate lives.
    """
    stripped = _without_postcodes(piece).strip(" \t.,;:|-–—/")
    if not stripped:
        return True  # nothing left to remove
    if len(stripped.split()) > ADDRESS_MAX_WORDS_PER_PIECE:
        return False
    if re.search(r"\d", stripped):
        return False  # a door, flat, floor, plot or sector number
    if ADDRESS_STRONG_RE.search(stripped) or ADDRESS_WEAK_RE.search(stripped):
        return False  # names a street or a building
    if _society_matches(stripped):
        return False  # names a housing society
    if ADDRESS_LANDMARK_RE.match(stripped):
        return False  # "Near Bus Stand": how to find the door
    return True


#: "CURRICULUM VITAE  C-14, Meghdoot Society": the title is not the address.
CV_TITLE_RE = re.compile(
    r"^\s*(?:curriculum\s+vitae|r[eé]sum[eé]|bio\s*-?\s*data|c\.?v\.?)\b[\s:\-–—|]*", re.IGNORECASE
)


def _after_title(text: str) -> int:
    match = CV_TITLE_RE.match(text)
    return match.end() if match else 0


def _is_confirmed_address(text: str) -> tuple[bool, int]:
    """
    Whether the line is an address beyond doubt, and where the address starts.

    True for a line that announces itself with an "Address:" label, and for one
    carrying unmistakable address structure - a door number, a flat or plot
    number, or a postcode. Such a line is stripped back to its place names
    wherever it sits on the CV, because a "Personal Details" block at the foot
    of a CV is every bit as identifying as one in the header.

    The second value is the offset the address begins at, so a label can be
    taken off along with the address it introduces.
    """
    label = ADDRESS_LABEL_RE.match(text)
    if label and label.end() < len(text):
        remainder = text[label.end():]
        # A bare "Location" as a column heading introduces nothing; require
        # something address-shaped after the label.
        if (
            PLACE_RE.search(remainder)
            or _has_address_context(remainder)
            or _is_lone_number(remainder)
            or _society_matches(remainder)
        ):
            return True, label.start()
    return _has_address_context(text), 0


def _looks_like_an_address(text: str) -> bool:
    """
    Whether a header line reads as an address without proving it.

    "12 Oakwood Road, Indiranagar, Bengaluru" has no flat number and no
    postcode, so nothing on it is conclusive - but short comma-separated
    pieces, most of them place names, is the shape of an address and not of a
    sentence. Deliberately narrow: this runs over the top of page 1, where a
    professional summary also lives.
    """
    pieces = [p.strip() for p in _pieces(text)]
    if len(pieces) < 2 or len(text.split()) > ADDRESS_MAX_WORDS_PER_LINE:
        return False
    if any(len(p.split()) > ADDRESS_MAX_WORDS_PER_PIECE for p in pieces):
        return False
    if not PLACE_RE.search(text):
        return False
    # Mostly place names, with at least one piece that is not. A line where
    # every piece is a place has nothing to remove; one where most pieces are
    # not ("Managed 12 people, based in London, grew the brand") is prose.
    places = sum(1 for p in pieces if _names_only_a_place(p))
    return places * 2 >= len(pieces) and places < len(pieces)


#: How far apart two lines of one address may sit, as a multiple of the line's
#: own height, and the most lines a single address is allowed to run to.
ADDRESS_BLOCK_LINE_GAP = 1.8
ADDRESS_BLOCK_MAX_LINES = 5

#: A "Label: value" row, as a Personal Details block is written: "Date of
#: Birth: 14 March 1988", "Languages known------------English, Hindi". Those
#: sit directly under an address and must not be mistaken for more of it.
#:
#: The separator has to be a colon, a run of dashes, or a spaced dash, so
#: "Ahmedabad-380001" - a city joined to its PIN - is not read as a label.
DETAIL_ROW_RE = re.compile(
    r"^[\s|•·]*"
    r"[A-Za-z][A-Za-z'’&./]*(?:[ ][A-Za-z'’&./]+){0,3}"
    r"(?:\s*:|\s*[-–—]{2,}|\s+[-–—]\s+)"
    r"\s*\S",
)


def _continues_an_address(text: str, protect: str) -> bool:
    """
    Whether a line is fragmentary enough to be another line of an address.

    An address is often typed over three or four lines - "2278, Raipur Kot ni
    rang," / "Raipur Gate," / "Ahmedabad-380001." - and only the line carrying
    the door number or the PIN proves what it is. The lines above it have to be
    recognised by company rather than by content.

    Deliberately requires evidence: a comma, a digit or a place name. Without
    that the job title sitting directly above the address would be swallowed
    with it.
    """
    stripped = text.strip()
    if not stripped or len(stripped.split()) > ADDRESS_MAX_WORDS_PER_LINE:
        return False
    if CONTACT_HEADING_RE.match(stripped):
        return False
    if re.match(r"[SDWC]\s*/\s*[O0o]\b", stripped):
        return False  # "S/O Ramesh Patel": whose son, not where
    if _protected_spans(stripped, protect):
        return False  # the candidate's own name line is never part of it
    # A line carrying a contact detail is a contact line, not an address one -
    # it would otherwise annex the address and take the city with it.
    if EMAIL_RE.search(stripped) or _url_spans(stripped):
        return False
    if any(True for _span in _phone_spans(stripped)):
        return False
    if _is_confirmed_address(stripped)[0]:
        return True  # proves itself, whatever shape the line is
    if DETAIL_ROW_RE.match(stripped):
        return False  # a Personal Details row, not more of the address
    return bool(
        "," in stripped or re.search(r"\d", stripped) or PLACE_RE.search(stripped)
    )


#: Labels that say what a number beside or under them is. Only short lines count
#: as labels, so a sentence that happens to use one of these words does not.
NUMBER_ADDRESS_LABEL_RE = re.compile(
    r"\b(?:address(?:es)?|addr|residence|residing|flat|house|door|plot|street"
    r"|road|pin\s*code|pincode|location)\b",
    re.IGNORECASE,
)
NUMBER_OTHER_LABEL_RE = re.compile(
    r"%|\b(?:marks?|results?|scores?|cgpa|cgpi|sgpa|gpa|grades?|percent(?:age)?"
    r"|aggregate|division|class|rank|total|obtained|out\s+of|year|date|duration"
    r"|period|batch|passing|semester|sem|salary|ctc|lpa|experience|exp|age)\b",
    re.IGNORECASE,
)
NUMBER_LABEL_MAX_WORDS = 4


def _number_labels(
    page_lines: list[tuple[str, list[tuple[int, int, pymupdf.Rect]]]],
) -> dict[int, bool]:
    """
    Lines whose only sign of an address is a number, judged by the labels nearby.

    Reads left and right along the row, then up the column past any other
    numbers, as a person reads a table. True when an address label is found,
    False when a marks, date or similar label is. Lines with no label either
    way are left out, and the line's own text decides.
    """
    boxes = _line_boxes(page_lines)

    def verdict(text: str) -> bool | None:
        if len(text.split()) > NUMBER_LABEL_MAX_WORDS:
            return None
        if NUMBER_ADDRESS_LABEL_RE.search(text):
            return True
        return False if NUMBER_OTHER_LABEL_RE.search(text) else None

    found: dict[int, bool] = {}
    for number, (text, _spans) in enumerate(page_lines):
        box = boxes[number]
        if box is None or _has_address_words(text):
            continue
        if not any(_is_door_number(p.strip(_NUMBER_EDGE)) for p in _pieces(text)):
            continue

        own_row: list[bool] = []
        above: list[int] = []
        for other, other_box in enumerate(boxes):
            if other == number or other_box is None:
                continue
            if _same_row(box, other_box):
                said = verdict(page_lines[other][0])
                if said is not None:
                    own_row.append(said)
            elif other_box.y1 <= box.y0 + 1 and _same_column(box, other_box):
                above.append(other)

        if own_row:
            found[number] = any(own_row)
            continue
        # Nearest first. Other numbers in the column are its values, so the
        # search carries on past them to the heading; any other text ends it.
        lowest = box.y0
        for other in sorted(above, key=lambda i: -boxes[i].y1):
            if lowest - boxes[other].y1 > box.height * ADDRESS_BLOCK_LINE_GAP:
                break
            other_text = page_lines[other][0]
            said = verdict(other_text)
            if said is not None:
                found[number] = said
                break
            if not re.search(r"\d", other_text) or len(other_text.split()) > 2:
                break
            lowest = boxes[other].y0
    return found


# ---------------------------------------------------------- CV sections ----

#: Which part of the CV a line sits in tells personal from professional when
#: there is no label beside it. A heading has to be a short line alone on its
#: row, so "Languages Known" in a details table does not end the section.
PERSONAL_HEADING_RE = re.compile(
    r"^(?:personal(?:\s+(?:details?|information|info|profile|particulars|data|background))?"
    r"|bio\s*-?\s*data"
    r"|contact(?:\s+(?:details?|information|info))?"
    r"|(?:(?:permanent|current|present|residential)\s+)?address)$",
    re.IGNORECASE,
)
PROFESSIONAL_HEADING_RE = re.compile(
    r"\b(?:experience|employment|education|educational|qualifications?|academics?"
    r"|examinations?|projects?|skills?|certifications?|achievements?|training"
    r"|internships?|summary|objective|responsibilities|career|awards?"
    r"|competenc(?:y|ies)|expertise|work\s+history)\b",
    re.IGNORECASE,
)
SECTION_HEADING_MAX_WORDS = 4

#: The professional sections whose entries are jobs or colleges, so an address
#: under them is that employer's or college's, not where the candidate lives.
WORK_HEADING_RE = re.compile(
    r"\b(?:experience|employment|work\s+history|internships?|projects?|training"
    r"|education|educational|qualifications?|academics?)\b",
    re.IGNORECASE,
)

#: Sections that come after the work and say nothing about it. An address typed
#: under one is the candidate's, so they end the section before them.
NEUTRAL_HEADING_RE = re.compile(
    r"^(?:declaration|hobbies|interests|languages?(?:\s+known)?|references?|strengths?)$",
    re.IGNORECASE,
)

#: A label saying the address is the candidate's own. "Location" and "City" are
#: left out: a job's entry uses those for the job's place.
OWN_ADDRESS_LABEL_RE = re.compile(
    r"^[\s|•·\-–—]*(?:(?:current|present|permanent|residential|residence|home|local"
    r"|correspondence|mailing|postal)\s+)?(?:address(?:es)?|addr|add\.|residence|residing\s+at)\b",
    re.IGNORECASE,
)

#: On a line in a professional section these name an employer or a college, so
#: its address is not the candidate's. Beside a street word they do the same
#: anywhere: "St. Xavier's College, Pune".
ORGANISATION_RE = re.compile(
    r"\b(?:pvt|private|ltd|limited|llp|inc|corp|company|bank|branch|office|factory"
    r"|plant|college|school|university|institute|hospital)\b",
    re.IGNORECASE,
)


def _line_boxes(
    page_lines: list[tuple[str, list[tuple[int, int, pymupdf.Rect]]]],
) -> list[pymupdf.Rect | None]:
    """The rectangle each line of text fills."""
    boxes: list[pymupdf.Rect | None] = []
    for _text, spans in page_lines:
        box = None
        for _s, _e, rect in spans:
            box = pymupdf.Rect(rect) if box is None else box | rect
        boxes.append(box)
    return boxes


def _same_row(box: pymupdf.Rect, other: pymupdf.Rect) -> bool:
    return min(box.y1, other.y1) - max(box.y0, other.y0) > 0.5 * min(box.height, other.height)


def _same_column(box: pymupdf.Rect, other: pymupdf.Rect) -> bool:
    return min(box.x1, other.x1) > max(box.x0, other.x0)


def _alone_on_row(number: int, boxes: list[pymupdf.Rect | None]) -> bool:
    box = boxes[number]
    return box is not None and not any(
        other != number and other_box is not None and _same_row(box, other_box)
        for other, other_box in enumerate(boxes)
    )


def _line_sections(
    page_lines: list[tuple[str, list[tuple[int, int, pymupdf.Rect]]]],
    carried: str | None,
) -> tuple[list[str | None], str | None]:
    """
    "personal", "work", "professional" or None for each line, and what the next
    page starts in. A line belongs to the nearest heading above it in its column,
    so each side of a two-column CV keeps its own section.
    """
    boxes = _line_boxes(page_lines)

    def heading_kind(cleaned: str) -> "str | None | bool":
        """The section a heading opens; False when the line is not a heading."""
        if PERSONAL_HEADING_RE.match(cleaned):
            return "personal"
        if NEUTRAL_HEADING_RE.match(cleaned):
            return None
        if PROFESSIONAL_HEADING_RE.search(cleaned):
            return "work" if WORK_HEADING_RE.search(cleaned) else "professional"
        return False

    def is_heading(text: str) -> bool:
        cleaned = text.strip(_NUMBER_EDGE)
        return bool(
            cleaned
            and ":" not in cleaned
            and not re.search(r"\d", cleaned)
            and len(cleaned.split()) <= SECTION_HEADING_MAX_WORDS
            and heading_kind(cleaned) is not False
        )

    def stands_as_heading(number: int) -> bool:
        """Alone on its row, or beside only other headings, as the columns' are."""
        box = boxes[number]
        return all(
            other == number or other_box is None or not _same_row(box, other_box) or is_heading(page_lines[other][0])
            for other, other_box in enumerate(boxes)
        )

    headings: list[tuple[int, str | None]] = []
    for number, (text, _spans) in enumerate(page_lines):
        if boxes[number] is None or not stands_as_heading(number):
            continue
        if SHORT_ADDRESS_LABEL_RE.match(text):
            headings.append((number, "personal"))  # "Add.:" is "Address" written short
        elif is_heading(text):
            headings.append((number, heading_kind(text.strip(_NUMBER_EDGE))))

    sections: list[str | None] = []
    for number, box in enumerate(boxes):
        section = carried
        if box is not None:
            best = None
            for heading, kind in headings:
                top = boxes[heading]
                if top.y0 <= box.y0 and _same_column(box, top) and (
                    best is None or top.y0 > best[0]
                ):
                    best = (top.y0, kind)
            if best:
                section = best[1]
        sections.append(section)
    if headings:
        carried = max(headings, key=lambda h: boxes[h[0]].y0)[1]
    return sections, carried


def _followed_by_address(number: int, boxes: list[pymupdf.Rect | None], page_lines) -> bool:
    """Whether the short lines straight under a number are a street or a city."""
    box = boxes[number]
    below = [
        i
        for i, other in enumerate(boxes)
        if other is not None and i != number and other.y0 >= box.y1 - 1 and _same_column(box, other)
    ]
    lowest = box.y1
    for other in sorted(below, key=lambda i: boxes[i].y0)[:3]:
        if boxes[other].y0 - lowest > box.height * ADDRESS_BLOCK_LINE_GAP:
            return False
        if not _alone_on_row(other, boxes):
            return False
        text = page_lines[other][0]
        if len(text.split()) > ADDRESS_MAX_WORDS_PER_PIECE:
            return False
        if ADDRESS_WEAK_RE.search(text) or _is_known_places(text):
            return True
        lowest = boxes[other].y1
    return False


def _stands_alone_at_the_end(
    number: int,
    boxes: list[pymupdf.Rect | None],
    page_lines: list[tuple[str, list[tuple[int, int, pymupdf.Rect]]]],
    protect: str,
) -> bool:
    """
    Whether a line is part of an address block closing the CV, cut off from the
    entry above it: a home address typed after the last heading. An employer's
    address sits against its job's lines, or has more of the CV after it.
    """
    box = boxes[number]
    column = sorted(
        (i for i, other in enumerate(boxes) if other is not None and (i == number or _same_column(box, other))),
        key=lambda i: boxes[i].y0,
    )
    position = column.index(number)

    def close(upper: int, lower: int) -> bool:
        height = max(1.0, min(boxes[upper].height, boxes[lower].height))
        return boxes[lower].y0 - boxes[upper].y1 <= height * ADDRESS_BLOCK_LINE_GAP

    def part_of_address(line: int) -> bool:
        return _continues_an_address(page_lines[line][0], protect)

    for lower, upper in zip(column[position + 1 :], column[position:]):
        if not close(upper, lower) or not part_of_address(lower):
            return False
    while position > 0 and close(column[position - 1], column[position]):
        if not part_of_address(column[position - 1]):
            return False
        position -= 1
    return True


def _address_label_on_row(number: int, boxes: list[pymupdf.Rect | None], page_lines) -> bool:
    """Whether the cell to the left of a line is the candidate's "Address" label."""
    box = boxes[number]
    return any(
        other_box is not None
        and other != number
        and _same_row(box, other_box)
        and other_box.x1 <= box.x0
        and bool(
            SHORT_ADDRESS_LABEL_RE.match(page_lines[other][0])
            or OWN_ADDRESS_LABEL_RE.match(page_lines[other][0])
            and len(page_lines[other][0].split()) <= SECTION_HEADING_MAX_WORDS
        )
        for other, other_box in enumerate(boxes)
    )


def _address_verdicts(
    page_lines: list[tuple[str, list[tuple[int, int, pymupdf.Rect]]]],
    sections: list[str | None],
    header_limit: float,
    last_page: bool = True,
    protect: str = "",
) -> dict[int, bool]:
    """
    Lines judged address (True) or not (False) from where they sit.

    Nearby labels come first (see _number_labels). With none, the section
    decides: under Personal Details or in the CV's header a number alone on its
    row, or a line naming a street, is the candidate's address. Under Experience
    or Education a number is marks or a date, and an address belongs to the job
    or college, so it stays, unless a label calls it the candidate's own or it
    stands alone at the very end of the CV. Under other professional headings,
    such as Skills, a postcode or a door plus a street is still removed unless
    it names an employer.
    """
    verdicts = _number_labels(page_lines)
    boxes = _line_boxes(page_lines)
    for number, (text, _spans) in enumerate(page_lines):
        box = boxes[number]
        if number in verdicts or box is None:
            continue
        section = sections[number]
        if section == "work":
            # "Address" as a line of its own opens a personal section; this is
            # the label inside the line, or in the cell to its left.
            labelled_own = bool(OWN_ADDRESS_LABEL_RE.match(text)) or _address_label_on_row(
                number, boxes, page_lines
            )
            if ORGANISATION_RE.search(text) or not (
                labelled_own
                or (
                    last_page
                    and _has_address_context(text)
                    and _stands_alone_at_the_end(number, boxes, page_lines, protect)
                )
            ):
                verdicts[number] = False
            continue
        lone = _is_lone_number(text) and _alone_on_row(number, boxes)
        street = (
            bool(ADDRESS_WEAK_RE.search(text))
            and not ORGANISATION_RE.search(text)
            and not DETAIL_ROW_RE.match(text.strip())
            and len(text.split()) <= ADDRESS_MAX_WORDS_PER_LINE
        )
        if section == "professional":
            door = any(_is_door_number(p.strip(_NUMBER_EDGE)) for p in _pieces(text))
            if ORGANISATION_RE.search(text) and _is_confirmed_address(text)[0]:
                verdicts[number] = False
            elif door and not _has_address_words(text) and not ADDRESS_WEAK_RE.search(text):
                verdicts[number] = False
        elif section == "personal":
            society = (
                bool(_society_matches(text))
                and ("," in text or bool(PLACE_RE.search(text)))
                and not ORGANISATION_RE.search(text)
                and not DETAIL_ROW_RE.match(text.strip())
                and len(text.split()) <= ADDRESS_MAX_WORDS_PER_LINE
            )
            if lone or street or society:
                verdicts[number] = True
        elif box.y0 <= header_limit:
            if lone or (street and ("," in text or PLACE_RE.search(text))):
                verdicts[number] = True
        elif lone and _followed_by_address(number, boxes, page_lines):
            verdicts[number] = True
        # A table cell beside "Address", whichever section its column falls in.
        if (
            number not in verdicts
            and (_society_matches(text) or ADDRESS_WEAK_RE.search(text))
            and not ORGANISATION_RE.search(text)
            and len(text.split()) <= ADDRESS_MAX_WORDS_PER_LINE
            and _address_label_on_row(number, boxes, page_lines)
        ):
            verdicts[number] = True
    return verdicts


# ----------------------------------------------------------- ID numbers ----

#: An individual's PAN (the fourth letter is always P), so a GSTIN or a
#: company's PAN is not caught without a label saying what it is.
PERSON_PAN_RE = re.compile(r"\b[A-Z]{3}P[A-Z]\d{4}[A-Z]\b")
AADHAAR_RE = re.compile(
    r"(?<![\d/-])[2-9]\d{3}[\s-]\d{4}[\s-]\d{4}(?![\d/-])"
    r"|(?<!\d)[2-9]\d{11}(?!\d)"
    r"|(?<![\w*])(?:[xX*]{4}[\s-]?){2}\d{4}(?!\d)"
)
DRIVING_LICENCE_RE = re.compile(r"\b[A-Z]{2}[-\s]?\d{2}[-\s]?(?:19|20)\d{2}[-\s]?\d{7}\b")
#: Too like a part or batch code to take on sight, so only in a personal section.
PERSONAL_ONLY_ID_RE = re.compile(r"\b[A-Z]\d{7}\b|\b[A-Z]{3}\d{7}\b")

_ID_LABEL = (
    r"(?:aadh?aa?r(?:\s*card)?|uid|pan(?:\s*card)?|passport"
    r"|driv(?:ing|er'?s?)\s*licen[cs]e|dl|voter(?:'?s)?(?:\s*(?:id|card))?)"
    r"(?:\s*(?:nos?\.?|number|num|#|id|details?))*"
)
_ID_VALUE = r"(?-i:[A-Z0-9*](?:[A-Z0-9*\s/-]{4,22})[A-Z0-9](?![A-Za-z0-9]))"
LABELLED_ID_RE = re.compile(
    rf"\b{_ID_LABEL}[\s.:#\-–—]*{_ID_VALUE}", re.IGNORECASE
)
ID_LABEL_ONLY_RE = re.compile(rf"^[\s|•·\-–—]*{_ID_LABEL}[\s.:#\-–—|]*$", re.IGNORECASE)
ID_VALUE_RE = re.compile(_ID_VALUE, re.IGNORECASE)


def _enough_digits(text: str) -> bool:
    return sum(ch.isdigit() for ch in text) >= 4


def _id_spans(text: str, personal: bool) -> list[tuple[int, int]]:
    """Where Aadhaar, PAN, passport, licence and voter ID numbers sit on a line."""
    spans = [m.span() for pattern in (PERSON_PAN_RE, DRIVING_LICENCE_RE) for m in pattern.finditer(text)]
    # Three years in a row are the same shape as a spaced Aadhaar number.
    spans += [
        m.span()
        for m in AADHAAR_RE.finditer(text)
        if not all(YEAR_RE.match(group) for group in re.split(r"[\s-]", m.group()))
    ]
    spans += [m.span() for m in LABELLED_ID_RE.finditer(text) if _enough_digits(m.group())]
    if personal:
        spans += [m.span() for m in PERSONAL_ONLY_ID_RE.finditer(text)]
    return spans


def _address_block_lines(
    lines: list[tuple[str, float, float]],
    protect: str,
    number_labels: dict[int, bool] | None = None,
    boxes: list[pymupdf.Rect | None] | None = None,
) -> set[int]:
    """
    The lines of a multi-line address that should come off whole.

    Grows a block outwards from every line that proves it is an address, then
    keeps only its **last** line - the one carrying the city - and marks the
    rest for removal. That is what reduces

        2278, Raipur Kot ni rang,
        Raipur Gate,
        Ahmedabad-380001.

    to "Ahmedabad": the earlier lines are the door and the street however they
    are worded, and the last line is where the place name lives. A one-line
    address is left to the piece-by-piece rules, which already keep its tail.

    A block only grows within its own column: on a two-column CV the line next
    to an address in the other column is unrelated, usually work experience.
    """
    order = sorted(range(len(lines)), key=lambda i: (lines[i][1], i))

    def in_column(index: int, other: int) -> bool:
        box, other_box = boxes[index] if boxes else None, boxes[other] if boxes else None
        return box is None or other_box is None or _same_column(box, other_box)

    def joins(column: list[int], candidate: int, neighbour: int) -> bool:
        text, top, bottom = lines[column[candidate]]
        _n_text, n_top, n_bottom = lines[column[neighbour]]
        height = max(1.0, min(bottom - top, n_bottom - n_top))
        gap = max(top, n_top) - min(bottom, n_bottom)
        if gap > height * ADDRESS_BLOCK_LINE_GAP:
            return False
        return _continues_an_address(text, protect)

    whole: set[int] = set()
    for index in order:
        confirmed = (number_labels or {}).get(index)
        if confirmed is None:
            confirmed = _is_confirmed_address(lines[index][0])[0]
        if not confirmed:
            continue
        column = [other for other in order if other == index or in_column(index, other)]
        position = column.index(index)
        block = [position]
        above = position - 1
        while above >= 0 and len(block) < ADDRESS_BLOCK_MAX_LINES:
            if not joins(column, above, block[0]):
                break
            block.insert(0, above)
            above -= 1
        below = position + 1
        while below < len(column) and len(block) < ADDRESS_BLOCK_MAX_LINES:
            if not joins(column, below, block[-1]):
                break
            block.append(below)
            below += 1
        after_building = False
        unfinished = False  # the line above ended partway through a landmark
        for p in block[:-1]:
            text = lines[column[p]][0]
            carried_on = unfinished
            tail = [piece.strip() for piece in _pieces(text)][-1]
            unfinished = bool(tail) and bool(
                ADDRESS_LANDMARK_RE.match(tail) or (carried_on and "," not in text)
            )
            # A line of its own under the building's name is the area.
            area = after_building and not carried_on and all(_is_area(piece) for piece in _pieces(text) if piece.strip())
            after_building = after_building or _names_a_building(text)
            if not area and not _protected_spans(text, protect) and not _is_known_places(text):
                whole.add(column[p])
        # The last line is kept for its city, but "B/H. Meghdoot Soc.," with
        # the city a line further on holds none.
        text = lines[column[block[-1]]][0]
        pieces = [piece for piece in _pieces(text) if piece.strip(" \t.,;:|-–—/")]
        if (
            len(block) > 1
            and _names_a_building(text)
            and not PLACE_RE.search(text)
            and not ORGANISATION_RE.search(text)
            and not _protected_spans(text, protect)
            and not any(_is_area(piece) or _area_after_building(piece) < len(piece) for piece in pieces)
        ):
            whole.add(column[block[-1]])
    return whole


def _looks_like_a_street(text: str) -> bool:
    """
    Whether a line in another column reads as part of an address on its own:
    a piece ending in a street word, a landmark, or a door number. A comma is
    not enough, as "Tally, GST, TDS," has them too; nor is a street word partway
    through, as in "Road Safety" or "Shop Floor management".
    """
    for piece in _pieces(text):
        stripped = piece.strip(" \t.,;:|-–—/")
        if ADDRESS_LANDMARK_RE.match(stripped) or _is_door_number(stripped):
            return True
        named = list(ADDRESS_WEAK_RE.finditer(stripped)) + _society_matches(stripped)
        if any(m.end() == len(stripped) for m in named):
            return True
    return False


def _address_across_columns(
    page_lines: list[tuple[str, list[tuple[int, int, pymupdf.Rect]]]],
    sections: list[str | None],
    number_labels: dict[int, bool],
    address_block: set[int],
    protect: str,
) -> set[int]:
    """
    Lines in another column that carry on an address, as when a table splits it
    across cells: "17, Parixit Society," | "Ghod Dod Road," | "Surat - 395 007".

    Sitting beside an address is not enough, since on a two-column CV work
    experience sits there too. The line must also read as an address, or lie
    between two parts of one on the same row. A work, education or skills
    section never counts.
    """
    boxes = _line_boxes(page_lines)
    known = {
        n
        for n, (text, _spans) in enumerate(page_lines)
        if n in address_block
        or number_labels.get(n)
        or (number_labels.get(n) is None and _is_confirmed_address(text)[0])
    }
    labels = {
        n
        for n, (text, _spans) in enumerate(page_lines)
        if SHORT_ADDRESS_LABEL_RE.match(text)
        or (CONTACT_HEADING_RE.match(text) and ADDRESS_HEADING_RE.search(text))
    }

    def may_join(number: int) -> bool:
        text = page_lines[number][0]
        stripped = text.strip()
        return not (
            boxes[number] is None
            or number in known
            or number in labels
            or number_labels.get(number) is False
            or sections[number] in ("professional", "work")
            or len(stripped.split()) > ADDRESS_MAX_WORDS_PER_LINE
            or ORGANISATION_RE.search(text)
            or DETAIL_ROW_RE.match(stripped)
            or CONTACT_HEADING_RE.match(text)
            or BARE_CONTACT_LABEL_RE.match(text)
            or EMAIL_RE.search(text)
            or _url_spans(text)
            or any(True for _span in _phone_spans(text))
            or _protected_spans(text, protect)
            or _is_known_places(text)
        )

    def next_door(number: int, other: int) -> bool:
        """Beside each other, in different columns, with nothing between them."""
        box, other_box = boxes[number], boxes[other]
        if other_box is None or _same_column(box, other_box):
            return False
        height = max(1.0, min(box.height, other_box.height))
        if max(box.y0, other_box.y0) - min(box.y1, other_box.y1) > height * ADDRESS_BLOCK_LINE_GAP:
            return False
        left, right = min(box.x1, other_box.x1), max(box.x0, other_box.x0)
        return not any(
            third_box is not None
            and third not in (number, other)
            and third_box.x0 >= left
            and third_box.x1 <= right
            and (_same_row(box, third_box) or _same_row(other_box, third_box))
            for third, third_box in enumerate(boxes)
        )

    def between_parts(number: int) -> bool:
        """Parts of the address, or its label, on both sides along the row."""
        box = boxes[number]
        row = [
            other
            for other, other_box in enumerate(boxes)
            if other != number
            and (other in known or other in labels)
            and other_box is not None
            and _same_row(box, other_box)
            and next_door(number, other)
        ]
        return any(boxes[n].x1 <= box.x0 for n in row) and any(boxes[n].x0 >= box.x1 for n in row)

    found: set[int] = set()
    grew = True
    while grew:  # a part found here can be the neighbour of the next one along
        grew = False
        for number in range(len(page_lines)):
            if not may_join(number):
                continue
            beside = any(next_door(number, other) for other in known)
            if between_parts(number) or (beside and _looks_like_a_street(page_lines[number][0])):
                known.add(number)
                found.add(number)
                grew = True
    return found


def _is_known_places(text: str) -> bool:
    """
    Whether a line is nothing but recognised place names, as in "Surat" above
    "Gujarat". Such a line is the city of a block, not its street, so it stays.

    Only whole pieces the place list knows count: "Raipur Gate" is a locality
    that happens to start with a city's name, and it still goes.
    """
    pieces = [_without_postcodes(p).strip(" \t.,;:|-–—/") for p in _pieces(text)]
    pieces = [p for p in pieces if p]
    return bool(pieces) and all(PLACE_RE.fullmatch(p) for p in pieces)


def _location_spans(
    text: str,
    protect: str,
    header: bool,
    labelled: bool | None = None,
    beside_contacts: bool = False,
) -> list[tuple[int, int, str]]:
    """
    The parts of a location line that identify where the candidate lives.

    Only the building, street and postcode go. The area, city and state stay,
    so the client still sees "Koramangala, Bengaluru" - just not the door the
    candidate lives behind.

    `header` says whether the line sits in the top slice of page 1. A confirmed
    address is stripped anywhere on the CV; the weaker "looks like an address"
    shape is only trusted in the header, where a candidate's own address sits.
    `beside_contacts` says the line is in the block with the candidate's phone
    and email; there that shape is enough to strip it like a confirmed address.

    `labelled` is what the labels nearby said about a number on this line (see
    _number_labels): False means it is marks or a date, so nothing goes.
    """
    if labelled is False:
        return []
    protected = _protected_spans(text, protect)

    def clashes(start: int, end: int) -> bool:
        return any(start < p_end and end > p_start for p_start, p_end in protected)

    confirmed, address_start = _is_confirmed_address(text)
    if beside_contacts and not confirmed and _looks_like_an_address(text):
        # In the block with the candidate's own phone and email, a line shaped
        # like an address is theirs: everything but the place names goes.
        confirmed = True
    if labelled:
        confirmed = True
        # A door number alone under an "Address" label: nothing else to keep.
        if _is_lone_number(text) and not clashes(0, len(text)):
            return [(0, len(text), "location")]
    if not confirmed and not (header and _looks_like_an_address(text)):
        if header and REDACT_CITY_AND_AREA:
            return [
                (m.start(), m.end(), "location")
                for m in PLACE_RE.finditer(text)
                if not clashes(m.start(), m.end())
            ]
        return []

    spans: list[tuple[int, int, str]] = [
        (m.start(), m.end(), "location")
        for pattern in (UK_POSTCODE_RE, PIN_CODE_RE)
        for m in pattern.finditer(text)
    ]
    spans += [(s, e, "location") for s, e in _spaced_pin_spans(text)]

    # The label goes with the address it introduced, the same way a bare
    # "Contact" heading goes once the details under it have gone.
    label = ADDRESS_LABEL_RE.match(text) if confirmed else None
    if label:
        spans.append((label.start(), label.end(), "location"))
        if _is_lone_number(text[label.end():]):
            spans.append((label.end(), len(text), "location"))

    if "," in text:
        # An address is written in comma-separated pieces. Keep the ones that
        # name an area, a city or a state; drop every other piece.
        loose = not confirmed
        context = _has_address_context(text)
        cursor = 0
        # "Surat - 395017 | +91 98250 12345": the phone and email are taken out
        # on their own, and must not make the city look like a door number.
        plain = text
        for s, e in [m.span() for m in EMAIL_RE.finditer(text)] + list(_phone_spans(text)):
            plain = plain[:s] + " " * (e - s) + plain[e:]
        for piece in _pieces(plain):
            start, end = cursor, cursor + len(piece)
            cursor = end + 1
            stripped = piece.strip(" \t|•·")
            if _names_only_a_place(stripped):
                continue
            # On a line that only looks like an address, a piece has to be
            # positively address-shaped before it is removed; on a confirmed
            # one, everything that is not a place name goes.
            if loose and not _is_address_piece(stripped, context):
                continue
            # "Royal Heights Vesu": the society goes, the area after it stays.
            area = _area_after_building(piece.rstrip())
            spans.append(
                (
                    start + (len(piece) - len(piece.lstrip())),
                    start + area,
                    "location",
                )
            )
    elif confirmed and len(text.split()) <= ADDRESS_MAX_WORDS_PER_LINE:
        # One run of words with no commas to separate the address from the
        # place. Cut from the start of the address through the last street or
        # building word, which leaves the area and city that follow it.
        matches = list(ADDRESS_STRONG_RE.finditer(text)) + list(
            ADDRESS_WEAK_RE.finditer(text)
        ) + _society_matches(text)
        if matches:
            spans.append((address_start, max(m.end() for m in matches), "location"))

    if REDACT_CITY_AND_AREA:
        spans += [(m.start(), m.end(), "location") for m in PLACE_RE.finditer(text)]

    building = _unnamed_building(text) if confirmed else None
    if building:
        spans.append((*building, "location"))

    title = _after_title(text)
    spans = [(max(s, title), e, cat) for s, e, cat in spans if e > title]
    return [(s, e, cat) for s, e, cat in spans if not clashes(s, e)]


def _protected_spans(text: str, protect: str) -> list[tuple[int, int]]:
    """Where the candidate's name sits on this line - never redacted."""
    spans: list[tuple[int, int]] = []
    if not protect:
        return spans
    parts = [p for p in re.split(r"[^A-Za-z]+", protect) if len(p) > 2]
    for part in parts:
        for match in re.finditer(rf"\b{re.escape(part)}\b", text, re.IGNORECASE):
            spans.append(match.span())
    return spans


#: Largest thing treated as a contact icon, and how far above or below the
#: redacted text it may sit. Sized for a glyph beside a line of text, not a
#: photograph. The vertical reach is about one line, so an icon still goes when
#: its own link has wrapped onto the next line - a common CV header.
ICON_MAX_SIZE = 40.0
ICON_MAX_DISTANCE = 16.0

#: Fonts that ship nothing but icons. Any glyph drawn in one is an icon,
#: whatever character the PDF claims it is.
ICON_FONT_RE = re.compile(
    r"awesome|icomoon|glyphicons?|octicons?|entypo|ionicons?|typicons?|socicon"
    r"|themify|feather|materialicons|linearicons|simple[\s-]*line|elegant"
    r"|foundation[\s-]*icons|dripicons|fontello|iconfont|icons?[\s-]*font"
    r"|devicons?|academicons|wingdings?|webdings|dingbats|marvosym"
    r"|bootstrap[\s-]*icons|remixicon|tabler|boxicons|icofont|flaticon|phosphor"
    r"|lucide|mdl2|fluent[\s-]*icons|material[\s-]*(?:icons|symbols)",
    re.IGNORECASE,
)

#: Characters that render as a bullet, a dash or a tick rather than a contact
#: icon. Separators are already swallowed with the text beside them, and these
#: must not pull an innocent line into the icon pass.
_NOT_ICON_CHARS = set("•·∙‣⁃–—‐‑‒―▪▫●◦○■□★☆✓✔✗✘→⇒»«※\uf0b7")


def _is_icon_glyph(char: str, font: str) -> bool:
    """
    Whether one character is a contact icon rather than real text.

    The GitHub, LinkedIn and envelope marks on a CV header are usually not
    pictures at all - they are glyphs from an icon font, mapped into Unicode's
    private use area or left unmapped entirely. Deleting the link text beside
    one leaves the mark behind, pointing at nothing.
    """
    if not char or char.isspace() or char in _NOT_ICON_CHARS:
        return False
    # An icon font's glyphs are icons even when the PDF maps them to letters.
    if font and ICON_FONT_RE.search(font):
        return True
    if char.isalnum():
        return False
    code = ord(char)
    return (
        code < 0x20 or 0x7F <= code <= 0x9F  # unmapped - Wingdings often reads as \x00
        or 0xE000 <= code <= 0xF8FF  # private use - where icon fonts live
        or 0xF0000 <= code <= 0x10FFFD  # supplementary private use
        or code == 0xFFFD  # a glyph the font could not map back to Unicode
        or 0x2600 <= code <= 0x27BF  # symbols and dingbats: envelope, phone
        or 0x1F300 <= code <= 0x1FAFF  # pictographs and emoji
    )


def _is_unmapped(char: str) -> bool:
    """A glyph the PDF gives no readable character for."""
    code = ord(char) if char else 0
    return (
        code < 0x20
        or 0x7F <= code <= 0x9F
        or 0xE000 <= code <= 0xF8FF
        or 0xF0000 <= code <= 0x10FFFD
        or code == 0xFFFD
    )


def _touching_runs(chars: list[tuple[str, str, pymupdf.Rect]]) -> list[list[int]]:
    """The page's characters grouped into words, by the space between them."""
    runs: list[list[int]] = []
    last: "tuple[str, pymupdf.Rect] | None" = None
    for i, (letter, font, rect) in enumerate(chars):
        if letter.isspace():
            last = None
            continue
        if (
            last is not None
            and last[0] == font
            and min(rect.y1, last[1].y1) - max(rect.y0, last[1].y0) > 0.5 * min(rect.height, last[1].height)
            and abs(rect.x0 - last[1].x1) <= max(1.0, rect.height * CHAR_WORD_GAP_RATIO)
        ):
            runs[-1].append(i)
        else:
            runs.append([i])
        last = (font, rect)
    return runs


def _unreadable_letters(
    chars: list[tuple[str, str, pymupdf.Rect]],
    runs: list[list[int]],
    targets: list[pymupdf.Rect],
) -> set[int]:
    """
    Glyphs with no readable character that are letters of a word, not icons.

    A name set in small capitals often uses special letter shapes the PDF has
    no character for. They look just like an icon font's glyphs, and sitting
    right above the phone and email they were taken out: "Asha Verma" came
    out as "Ash  Ve m". A letter touches the rest of its word in the same font;
    an icon stands on its own, or against a detail that is going.
    """
    letters: set[int] = set()
    for run in runs:
        if ICON_FONT_RE.search(chars[run[0]][1] or ""):
            continue
        odd = [i for i in run if _is_unmapped(chars[i][0]) and chars[i][0] not in _NOT_ICON_CHARS]
        if not odd:
            continue
        plain = [i for i in run if chars[i][0].isalnum()]
        staying = [i for i in plain if not _mostly_covered(chars[i][2], targets)]
        if staying or (not plain and len(odd) >= 3):
            letters.update(odd)
    return letters


def _outlined_lettering(rects: list[pymupdf.Rect]) -> set[int]:
    """
    Shapes that are the letters of a heading drawn as artwork.

    Design tools can turn a name into outlines, one small shape a letter. Five
    or more side by side on one row are lettering, not contact icons.
    """
    small = [
        i for i, r in enumerate(rects)
        if 0 < r.width <= ICON_MAX_SIZE and 4 < r.height <= ICON_MAX_SIZE
    ]
    small.sort(key=lambda i: rects[i].x0)
    found: set[int] = set()
    used: set[int] = set()
    for first in small:
        if first in used:
            continue
        chain = [first]
        for i in small:
            last = rects[chain[-1]]
            rect = rects[i]
            if (
                i not in used
                and rect.x0 >= last.x1 - 0.2 * last.width
                and rect.x0 - last.x1 <= 0.6 * max(last.height, rect.height)
                and _same_row(rect, last)
                and i != first
            ):
                chain.append(i)
        if len(chain) >= 5:
            found.update(chain)
            used.update(chain)
    return found


def _page_characters(page: pymupdf.Page) -> list[tuple[str, str, pymupdf.Rect]]:
    """Every character on the page, with the font it is drawn in and its box."""
    chars: list[tuple[str, str, pymupdf.Rect]] = []
    try:
        blocks = page.get_text("rawdict").get("blocks", [])
    except Exception:  # a damaged text layer must not stop the redaction
        return chars
    for block in blocks:
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                font = span.get("font", "")
                for char in span.get("chars", []):
                    chars.append((char.get("c", ""), font, pymupdf.Rect(char["bbox"])))
    return chars


def _icon_glyph_rects(
    chars: list[tuple[str, str, pymupdf.Rect]], letters: set[int]
) -> list[pymupdf.Rect]:
    """Every character on the page that is really an icon."""
    return [
        rect
        for i, (letter, font, rect) in enumerate(chars)
        if i not in letters and _is_icon_glyph(letter, font)
    ]


def _mostly_covered(rect: pymupdf.Rect, targets: list[pymupdf.Rect]) -> bool:
    """Whether a character already sits inside something being redacted."""
    area = rect.get_area()
    if area <= 0:
        return True
    return any((rect & target).get_area() > area * 0.5 for target in targets)


#: How far a redaction box is grown around an icon, so no fringe is left.
ICON_PADDING = 1.0

#: How far a redaction box may reach into a character that is staying, as a
#: share of that character's own size, and its ceiling in points.
#:
#: A box reaching about a tenth of the way into a glyph deletes the whole
#: glyph - which is how an icon sitting flush against "Pune/ Mumbai" took the
#: "P" with it. The allowance is a share rather than a fixed distance because
#: the threshold scales with the type: 0.45pt is enough to lose a letter at
#: 6pt, where it is nowhere near enough at 20pt.
ICON_SAFE_INTRUSION_RATIO = 0.05
ICON_SAFE_INTRUSION_MAX = 0.5


def _clear_of_letters(box: pymupdf.Rect, keepers: list[pymupdf.Rect]) -> pymupdf.Rect:
    """
    Trim a detail's box so it does not reach into letters that are staying.

    Lines set close together overlap: the box around the phone number reaches
    into the foot of the name above it, which deleted those letters or painted
    over half of one. A glyph goes when any fair part of it is in the box, so
    the detail is still removed in full from a trimmed one. The middle of the
    detail's own line is always kept in the box.
    """
    trimmed = pymupdf.Rect(box)
    x0, y0, x1, y1 = box
    top, bottom = y0 + 0.35 * (y1 - y0), y1 - 0.35 * (y1 - y0)
    for other in keepers:
        ox0, oy0, ox1, oy1 = other
        if ox0 >= x1 or ox1 <= x0 or oy0 >= y1 or oy1 <= y0:
            continue
        across = min(ICON_SAFE_INTRUSION_MAX, (ox1 - ox0) * ICON_SAFE_INTRUSION_RATIO)
        down = min(ICON_SAFE_INTRUSION_MAX, (oy1 - oy0) * ICON_SAFE_INTRUSION_RATIO)
        same_line = min(y1, oy1) - max(y0, oy0) > 0.65 * min(y1 - y0, oy1 - oy0)
        if same_line:
            # A neighbour on the same line: at most a sliver, from the kerning.
            if (ox0 + ox1) / 2 >= x1:
                trimmed.x1 = min(trimmed.x1, ox0 + across)
            elif (ox0 + ox1) / 2 <= x0:
                trimmed.x0 = max(trimmed.x0, ox1 - across)
        elif oy0 + oy1 < y0 + y1:
            trimmed.y0 = max(trimmed.y0, min(oy1 - down, top))
        else:
            trimmed.y1 = min(trimmed.y1, max(oy0 + down, bottom))
    return trimmed if trimmed.x1 - trimmed.x0 > 0.5 else pymupdf.Rect(box)


def _safe_icon_box(
    core: pymupdf.Rect, keepers: list[pymupdf.Rect]
) -> "pymupdf.Rect | None":
    """
    Pad an icon's box, then pull it back off any text that is staying.

    Padding is what makes the icon disappear cleanly, but on a tight header the
    pad reaches into the letter beside it and deletes it. The box is clipped to
    whichever side the letter sits on, so the icon still goes and the word does
    not.
    """
    box = pymupdf.Rect(core) + (
        -ICON_PADDING,
        -ICON_PADDING,
        ICON_PADDING,
        ICON_PADDING,
    )
    for other in keepers:
        if (box & other).is_empty:
            continue
        across = min(ICON_SAFE_INTRUSION_MAX, other.width * ICON_SAFE_INTRUSION_RATIO)
        down = min(ICON_SAFE_INTRUSION_MAX, other.height * ICON_SAFE_INTRUSION_RATIO)
        if other.x0 >= core.x1:  # the text sits to the right
            box.x1 = min(box.x1, other.x0 + across)
        elif other.x1 <= core.x0:  # to the left
            box.x0 = max(box.x0, other.x1 - across)
        elif other.y0 >= core.y1:  # below
            box.y1 = min(box.y1, other.y0 + down)
        elif other.y1 <= core.y0:  # above
            box.y0 = max(box.y0, other.y1 - down)
        elif other.x0 - core.x0 > core.x1 - other.x1:
            # The letter overlaps the icon's own box. The letter wins; clip to
            # whichever side leaves the most of the icon covered.
            box.x1 = min(box.x1, other.x0 + across)
        else:
            box.x0 = max(box.x0, other.x1 - across)

    if box.x1 - box.x0 <= 0.5 or box.y1 - box.y0 <= 0.5:
        return None  # clipped away to nothing - leave the page alone
    return box


def _outermost(boxes: list[pymupdf.Rect]) -> list[pymupdf.Rect]:
    """
    The icon boxes not lying inside another one.

    A phone icon is often a dark square with a white handset drawn on it, and
    both pieces are found. The handset's box is filled with the colour around
    it - the dark square - so on its own it would paint a dark patch back over
    the cleaned spot. Only the outer box is redacted, filled from the paper.
    """
    def inside(box: pymupdf.Rect, other: pymupdf.Rect) -> bool:
        area = box.get_area()
        return area > 0 and (box & other).get_area() >= area * 0.9

    kept: list[pymupdf.Rect] = []
    for i, box in enumerate(boxes):
        if any(
            j != i
            and inside(box, other)
            and (other.get_area() > box.get_area() or (other.get_area() == box.get_area() and j < i))
            for j, other in enumerate(boxes)
        ):
            continue
        kept.append(box)
    return kept


#: A hyperlink that only ever leads to a way of contacting the candidate.
CONTACT_URI_RE = re.compile(
    r"^\s*(?:mailto:|tel:|callto:|skype:|whatsapp:|sms:)"
    rf"|(?:^|[/.@])(?:{_SOCIAL_SITES})\.{_SOCIAL_TLDS}(?:[/:?#]|$)",
    re.IGNORECASE,
)


def _contact_links(page: pymupdf.Page) -> list[tuple[pymupdf.Rect, str]]:
    """
    Where the page's contact hyperlinks sit, and where they point.

    A header often hangs the link on the icon alone, with no address written
    out in text for the patterns above to match. The link's own rectangle is
    then the only thing that says where the GitHub mark is.
    """
    found: list[tuple[pymupdf.Rect, str]] = []
    for link in page.get_links():
        uri = link.get("uri") or ""
        rect = link.get("from")
        if rect and uri and CONTACT_URI_RE.search(uri):
            found.append((pymupdf.Rect(rect), uri))
    return found


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _link_text_spans(
    spans: list[tuple[int, int, pymupdf.Rect]],
    text: str,
    links: list[tuple[pymupdf.Rect, str]],
) -> list[tuple[int, int]]:
    """
    Text on this line that is the visible label of a profile link.

    A header often writes just "LinkedIn" or "GitHub" and hangs the address on
    the word. The word goes when it names the site, is the handle the link
    points at, or is a badge's few letters such as "in". A company name linked
    to the company's LinkedIn page is none of those, so it stays.
    """
    found: list[tuple[int, int]] = []
    for rect, uri in links:
        inside = [
            start
            for start, _end, char_rect in spans
            if not text[start].isspace()
            and pymupdf.Point(
                (char_rect.x0 + char_rect.x1) / 2, (char_rect.y0 + char_rect.y1) / 2
            )
            in rect
        ]
        if not inside:
            continue
        start, end = min(inside), max(inside) + 1
        label = _squash(text[start:end])
        if (
            SOCIAL_WORD_RE.fullmatch(text[start:end])
            or len(label) <= 3
            or label in _squash(uri)
        ):
            found.append((start, end))
    return found


def _icon_redact_options() -> dict:
    """
    How the icon pass is allowed to treat artwork.

    Blanks the icon's pixels rather than deleting the whole image, so an icon
    that happens to be part of a larger sprite does not take the sprite with
    it, and removes vector art only when a redaction box covers it entirely.
    """
    options: dict = {
        "images": getattr(
            pymupdf, "PDF_REDACT_IMAGE_PIXELS", pymupdf.PDF_REDACT_IMAGE_REMOVE
        )
    }
    graphics = getattr(pymupdf, "PDF_REDACT_LINE_ART_REMOVE_IF_COVERED", None)
    if graphics is not None:
        options["graphics"] = graphics
    return options


_ICON_REDACT_OPTIONS = _icon_redact_options()


def _contact_icons(
    page: pymupdf.Page,
    targets: list[pymupdf.Rect],
    chars: list[tuple[str, str, pymupdf.Rect]],
    letters: set[int],
    drawings: list[pymupdf.Rect],
    name_is_text: bool,
) -> list[pymupdf.Rect]:
    """
    The icons belonging to the contact details that have just been removed.

    A CV header usually pairs each detail with an icon - an envelope, a phone,
    the LinkedIn and GitHub marks. Deleting the text on its own leaves a row of
    orphaned glyphs, which both looks wrong and still says where to find the
    candidate. Three kinds turn up and all three are collected: icon-font
    glyphs, small images, and small pieces of vector art.

    Anything icon-sized on, or within a line of, a row that lost contact
    details counts. Matching horizontally as well was too strict: a header
    routinely wraps, leaving the GitHub mark at the right-hand end of one row
    and the address it pointed at on the next.
    """
    if not targets:
        return []

    candidates: list[pymupdf.Rect] = _icon_glyph_rects(chars, letters)
    try:
        for image in page.get_images(full=True):
            candidates.extend(page.get_image_rects(image[0]))
    except Exception:  # image geometry is best-effort only
        pass
    # Only a CV whose name is not in its text can have it drawn as outlines.
    lettering = set() if name_is_text else _outlined_lettering(drawings)
    candidates.extend(rect for i, rect in enumerate(drawings) if i not in lettering)

    found: list[pymupdf.Rect] = []
    for rect in candidates:
        if rect.width > ICON_MAX_SIZE or rect.height > ICON_MAX_SIZE:
            continue
        if rect.width <= 0 or rect.height <= 0:
            continue
        middle = (rect.y0 + rect.y1) / 2
        if any(
            target.y0 - ICON_MAX_DISTANCE <= middle <= target.y1 + ICON_MAX_DISTANCE
            for target in targets
        ):
            found.append(pymupdf.Rect(rect))
    return found


def _icon_only_links(page: pymupdf.Page, link_rects: list[pymupdf.Rect]) -> list[pymupdf.Rect]:
    """
    Contact links that are drawn as an icon with no address written beside it.

    Nothing in the text layer gives these away, so the link's own rectangle is
    what gets redacted. Only taken when the rectangle is icon-sized and holds
    at most a badge's few letters, so a link wrapped around a line of prose is
    left alone.
    """
    found: list[pymupdf.Rect] = []
    for rect in link_rects:
        if rect.width > ICON_MAX_SIZE * 2 or rect.height > ICON_MAX_SIZE * 2:
            continue
        try:
            text = page.get_textbox(rect)
        except Exception:
            continue
        # Nothing readable, or only a badge's letters ("in").
        if sum(ch.isalnum() for ch in text) <= 3:
            found.append(pymupdf.Rect(rect))
    return found


def _values_on_row(
    number: int,
    geometry: list[tuple[str, float, float]],
    page_lines: list[tuple[str, list[tuple[int, int, pymupdf.Rect]]]],
) -> list[int]:
    """
    The lines sitting to the right of a label on the same row - its value.

    A Personal Details table is typed as "Address" in one column and
    ": E-202, ..." in the next, and the PDF keeps the two as separate lines.
    """
    _text, top, bottom = geometry[number]
    label_spans = page_lines[number][1]
    if not label_spans:
        return []
    label_right = max(rect.x1 for _s, _e, rect in label_spans)
    found: list[int] = []
    for other, (_o_text, o_top, o_bottom) in enumerate(geometry):
        o_spans = page_lines[other][1]
        if other == number or not o_spans:
            continue
        overlap = min(bottom, o_bottom) - max(top, o_top)
        if overlap <= 0.5 * min(bottom - top, o_bottom - o_top):
            continue
        if min(rect.x0 for _s, _e, rect in o_spans) >= label_right:
            found.append(other)
    return found


def _value_below(number: int, boxes: list[pymupdf.Rect | None]) -> int | None:
    """The line straight under a label in its column, as in a CV's sidebar."""
    box = boxes[number]
    if box is None:
        return None
    below = [
        other
        for other, other_box in enumerate(boxes)
        if other_box is not None
        and other != number
        and other_box.y0 >= box.y0 + box.height * 0.5
        and _same_column(box, other_box)
    ]
    if not below:
        return None
    nearest = min(below, key=lambda other: boxes[other].y0)
    gap = boxes[nearest].y0 - box.y1
    return nearest if gap <= box.height * ADDRESS_BLOCK_LINE_GAP else None


_OPENERS = {"(": ")", "[": "]", "{": "}", "<": ">"}

#: What a number is for, written after it: "(M)", "(WhatsApp)".
AFTER_DETAIL_RE = re.compile(
    r"\s*[(\[]\s*(?:m|r|o|h|w|p|mob|mobile|cell|res|residence|resi|off|office|home|work"
    r"|personal|whats\s*app|call|calling|primary|alt|alternate|emergency|self)\s*\.?\s*[)\]]",
    re.IGNORECASE,
)

#: A short label left pointing at a detail that has gone: "M:", "Ph.", "Pin No".
SHORT_LABEL = r"(?:[MPTECWRO]|Ph|Mo|Tel|Mob|Cell)"
SHORT_LABEL_LINE_RE = re.compile(rf"[\s|•·,;/(\[]*{SHORT_LABEL}\s*[.:\-–—)]+\s*", re.IGNORECASE)
LABEL_BEFORE_DETAIL_RE = re.compile(
    rf"(?:(?:^|(?<=[\s|•·,;/(\[])){SHORT_LABEL}\s*\.?\s*:"
    r"|\b(?:pin|zip|postal|post)(?:\s*code)?(?:\s*(?:nos?|number))?)[\s.:\-–—]*$",
    re.IGNORECASE,
)
SITE_LABEL_BEFORE_RE = re.compile(
    rf"(?:^|(?<=[|•·●▪,;]))\s*{_SOCIAL_LABEL}[\s:\-–—(\[<]*$", re.IGNORECASE
)

#: Left with nothing but this, a scrap between two removed details goes too.
SCRAP_RE = re.compile(rf"\s*(?:and|or|\d{{1,2}}\s*[.)]|{SHORT_LABEL}\s*[.:\-–—)]+)\s*", re.IGNORECASE)

LEADING_MARKS_RE = re.compile(r"^[\s.,;:|/&\-–—)\]}>•·●▪]+")
TRAILING_MARKS_RE = re.compile(r"[\s,;:|/&\-–—(\[{<•·●▪]+$")


def _bracket_pairs(text: str) -> list[tuple[int, int]]:
    pairs: list[tuple[int, int]] = []
    stack: list[int] = []
    for i, ch in enumerate(text):
        if ch in _OPENERS:
            stack.append(i)
        elif ch in _OPENERS.values():
            for depth in range(len(stack) - 1, -1, -1):
                if _OPENERS[text[stack[depth]]] == ch:
                    pairs.append((stack[depth], i))
                    del stack[depth:]
                    break
    return pairs


def _removed_characters(text: str, hits: list[tuple[int, int, str]]) -> set[int]:
    """
    Which characters of a line go: its details, and the marks they leave.

    Taking only the detail left "(", ")", "(M)", "&", "M:" or "Pin No" behind,
    which looks careless on a CV sent to a client. Only marks beside something
    removed are touched, so a line that lost nothing is never changed.
    """
    gone: set[int] = set()
    for start, end, _category in hits:
        gone.update(range(*_widen(text, start, end)))
    if not gone:
        return gone
    site_starts = [s for s, _e, category in hits if category == "url"]
    pairs = _bracket_pairs(text)

    for _round in range(6):
        before = len(gone)
        for i, j in pairs:
            if not any(k in gone for k in range(i, j + 1)):
                continue
            inside = [k for k in range(i + 1, j) if text[k].isalnum()]
            if not any(k not in gone for k in inside):
                gone.update(range(i, j + 1))
            elif i in gone or j in gone or inside[0] in gone or inside[-1] in gone:
                gone.update((i, j))

        start = 0
        while start < len(text):
            if start in gone:
                start += 1
                continue
            end = start
            while end < len(text) and end not in gone:
                end += 1
            scrap = text[start:end]
            if not any(ch.isalnum() for ch in scrap) or SCRAP_RE.fullmatch(scrap):
                gone.update(range(start, end))
            else:
                if start > 0:
                    match = AFTER_DETAIL_RE.match(scrap) or LEADING_MARKS_RE.match(scrap)
                    if match:
                        gone.update(range(start, start + match.end()))
                if end < len(text):
                    match = LABEL_BEFORE_DETAIL_RE.search(scrap)
                    if not match and any(end <= s <= end + 4 for s in site_starts):
                        match = SITE_LABEL_BEFORE_RE.search(scrap)
                    match = match or TRAILING_MARKS_RE.search(scrap)
                    if match:
                        gone.update(range(start + match.start(), end))
            start = end
        if len(gone) == before:
            break
    # A kept bracket whose partner was swept up as a loose mark goes as well.
    for i, j in pairs:
        if (i in gone) != (j in gone):
            gone.update((i, j))
    return gone


def _clear_marks_beside(
    page_lines: list[tuple[str, list[tuple[int, int, pymupdf.Rect]]]],
    boxes: list[pymupdf.Rect | None],
    removed: list[set[int]],
) -> None:
    """
    Take marks away that sit in a piece of text of their own beside a detail.

    A PDF often stores "(", "|", "•" or "M:" apart from the number next to it,
    so the line they are on lost nothing itself.
    """
    if not any(removed):
        return

    def edge_gone(number: int, last: bool) -> bool:
        text = page_lines[number][0]
        shown = [i for i, ch in enumerate(text) if not ch.isspace()]
        return bool(shown) and shown[-1 if last else 0] in removed[number]

    for _round in range(3):
        changed = False
        for n, (text, _spans) in enumerate(page_lines):
            box = boxes[n]
            shown = [i for i, ch in enumerate(text) if not ch.isspace() and i not in removed[n]]
            if box is None or not shown:
                continue
            reach = 4 * box.height
            left = right = None
            for other, other_box in enumerate(boxes):
                if other == n or other_box is None or not _same_row(box, other_box):
                    continue
                if other_box.x1 <= box.x0 + 2 and box.x0 - other_box.x1 <= reach:
                    if left is None or other_box.x1 > boxes[left].x1:
                        left = other
                elif other_box.x0 >= box.x1 - 2 and other_box.x0 - box.x1 <= reach:
                    if right is None or other_box.x0 < boxes[right].x0:
                        right = other
            after_gap = left is not None and edge_gone(left, last=True)
            before_gap = right is not None and edge_gone(right, last=False)
            under = None if right is not None else _value_below(n, boxes)
            take: set[int] = set()
            if not (after_gap or before_gap):
                # "Surat-" with the postcode wrapped onto the next line.
                if (
                    under is not None
                    and re.search(r"[A-Za-z]\s*[-–—]\s*$", text)
                    and edge_gone(under, last=False)
                    and page_lines[under][0].strip()[:1].isdigit()
                ):
                    take = set(range(TRAILING_MARKS_RE.search(text).start(), len(text)))
            elif not any(text[i].isalnum() for i in shown):
                rule = len(shown) > 3 and len({text[i] for i in shown}) == 1
                if not rule and not any(_is_icon_glyph(text[i], "") for i in shown):
                    take = set(range(len(text)))
            elif before_gap and SHORT_LABEL_LINE_RE.fullmatch(text):
                take = set(range(len(text)))
            else:
                if before_gap:
                    match = TRAILING_MARKS_RE.search(text)
                    # "DOB:" is a label of its own, not a mark left over.
                    if match and ":" not in match.group():
                        take |= set(range(match.start(), len(text)))
                if after_gap:
                    match = re.match(r"\s*[|,;/&)\]–—-]+\s*", text)
                    if match:
                        take |= set(range(match.end()))
            if take - removed[n]:
                removed[n] |= take
                changed = True
        if not changed:
            return


#: A link too long for its column carries on underneath, and there the rest of
#: it ("ma-1a2b3c4d5") no longer looks like a link.
WRAP_LINE_GAP = 0.9
_LINK_TOKEN_RE = re.compile(r"[A-Za-z0-9._~%/?#=&+@-]*[A-Za-z0-9][A-Za-z0-9._~%/?#=&+@-]*")
#: A link that plainly stops short: "https://", "linkedin.com/in/", "asha-".
_LINK_UNFINISHED_RE = re.compile(
    rf"(?:://|www\.|[-_=?&%]|(?:{_SOCIAL_SITES})\.{_SOCIAL_TLDS}/(?:(?:in|pub|company|profile|u|user|users)/?)?)$",
    re.IGNORECASE,
)
#: The start of a profile address too short to be recognised by itself.
_SITE_BROKEN_RE = re.compile(
    rf"(?:https?:?/{{0,2}}|(?:https?://)?(?:www\.)?(?:{_SOCIAL_SITES})(?:\.[a-z]{{0,3}}/?)?)$", re.IGNORECASE
)
#: The number LinkedIn puts at the end of a profile's name.
_PROFILE_NUMBER_RE = re.compile(r"(?:^|-)(?=[a-z]*\d)(?=\d*[a-z])[0-9a-z]{6,10}/?$")


def _lined_up(box: pymupdf.Rect, other: pymupdf.Rect, start: float) -> bool:
    """Whether a line starts, ends or is centred where the one above it does."""
    slack = 0.6 * max(box.height, other.height)
    return (
        min(abs(other.x0 - box.x0), abs(other.x0 - start), abs(other.x1 - box.x1)) <= slack
        or abs((other.x0 + other.x1) - (box.x0 + box.x1)) <= 2 * slack
    )


def _finishes_link(link: str, rest: str, whole_line: bool, full_width: bool) -> bool:
    """Whether `rest`, on the line below, is the end of `link` above it."""
    if _is_known_places(rest):
        return False
    if _LINK_UNFINISHED_RE.search(link) or rest[0] in "/?=&#":
        return True
    if _SITE_BROKEN_RE.search(link) and URL_RE.fullmatch(link + rest) and re.search(r"[./]", rest):
        return True
    if not whole_line:
        return False
    # Ordinary words under a link start with a capital or have a space.
    ordinary = not rest[0].islower() or rest != rest.lower()
    if not re.search(r"linkedin\.", link, re.IGNORECASE):
        # Under a project's link, "python" or "html/css" is a skill: only a
        # link that filled its column has run on, and not into a plain word.
        return full_width and not ordinary and bool(re.search(r"[\d_/=]", rest))
    number = _PROFILE_NUMBER_RE.search(link)
    if number and len(number.group().strip("-/")) >= 8:
        return False  # the profile's number ends it
    if _PROFILE_NUMBER_RE.search(rest) or not ordinary:
        return True
    # The number itself cut in two: "asha-1a2b" above "3c4d5".
    return bool(re.search(r"-[0-9a-z]*\d[0-9a-z]*$", link)) and bool(
        re.search(r"-[0-9a-z]{8,9}$", link + rest)
    )


def _wrapped_contacts(
    page_lines: list[tuple[str, list[tuple[int, int, pymupdf.Rect]]]],
    boxes: list[pymupdf.Rect | None],
    line_hits: list[list[tuple[int, int, str]]],
    protect: str,
) -> None:
    """Add the other half of every link or email that runs onto the next line."""
    order = sorted((n for n, box in enumerate(boxes) if box is not None), key=lambda n: boxes[n].y0)
    carried: dict[int, str] = {}  # the link so far, for one on three lines

    def column_end(box: pymupdf.Rect) -> float:
        return max(b.x1 for b in boxes if b is not None and abs(b.x0 - box.x0) <= box.height)

    for number in order:
        text, spans = page_lines[number]
        last = re.search(r"\S+(?=\s*$)", text)
        below = _value_below(number, boxes)
        if last is None or below is None:
            continue
        box, under = boxes[number], boxes[below]
        lower = page_lines[below][0]
        first = re.match(r"\s*([^\s|,;]+)", lower)
        if first is None or under.y0 - box.y1 > WRAP_LINE_GAP * min(box.height, under.height):
            continue
        rest = first.group(1)
        whole_line = not lower[first.end():].strip(" \t|,;")
        if not _LINK_TOKEN_RE.fullmatch(rest) or not 0.75 <= under.height / box.height <= 1.33:
            continue
        # A link often has the candidate's name in it; the name itself, printed
        # as words, is never touched.
        if _protected_spans(lower, protect) and not (whole_line and re.search(r"[-\d_/@.]|^[a-z]+$", rest)):
            continue
        hit = next(
            ((s, e, cat) for s, e, cat in line_hits[number]
             if cat in ("url", "email") and s < last.end() <= e),
            None,
        )
        token = text[last.start():last.end()]
        start = next((rect.x0 for s, _e, rect in spans if s == last.start()), box.x0)
        if not _lined_up(box, under, start):
            continue
        known = bool(EMAIL_RE.search(rest) or _url_spans(rest))

        category = ""
        if hit is not None and hit[2] == "url":
            link = carried.get(number, "") + token
            if re.search(r"[./]", link) and not known and _finishes_link(
                link, rest, whole_line, box.x1 - box.x0 >= 0.85 * (column_end(box) - box.x0)
            ):
                category = "url"
        elif hit is not None:
            # "asha@example.co" above "m".
            if whole_line and re.search(r"\.co$", token) and re.fullmatch(r"m|\.[a-z]{2}", rest):
                category = "email"
        elif "@" not in token and _SITE_BROKEN_RE.search(token) and URL_RE.fullmatch(token + rest):
            category = "url"
        elif ("@" in token) != ("@" in rest) and EMAIL_RE.fullmatch(token + rest):
            # Split at or after the @, or inside the name before it. There the
            # half above has to look like one: "asha.v12", not a word.
            if "@" in token or rest[0] == "@" or (
                token == text.strip() and re.fullmatch(r"(?=.*[\d._])[a-z0-9._+-]+", token)
            ):
                category = "email"
        if not category:
            continue
        if hit is None:
            line_hits[number].append((last.start(), last.end(), category))
        line_hits[below].append((first.start(1), first.end(1), category))
        if whole_line and category == "url":
            carried[below] = carried.get(number, "") + token


def _linkedin_badges(
    page_lines: list[tuple[str, list[tuple[int, int, pymupdf.Rect]]]],
    boxes: list[pymupdf.Rect | None],
    line_hits: list[list[tuple[int, int, str]]],
) -> None:
    """
    Remove a LinkedIn mark typed as the plain letters "in" beside its link.

    To the PDF it is a word like any other, so the icon tests never see it.
    """
    for number, (text, spans) in enumerate(page_lines):
        starts = [
            s for s, e, cat in line_hits[number]
            if cat == "url" and re.search(r"linked\s*in", text[s:e], re.IGNORECASE)
        ]
        if not starts or boxes[number] is None:
            continue
        start = min(starts)
        typed = re.search(r"(?:^|[|•·●▪])\s*(in)\s+$", text[:start], re.IGNORECASE)
        if typed:
            line_hits[number].append((typed.start(1), typed.end(1), "url"))
        left = next((rect.x0 for s, _e, rect in spans if s == start), boxes[number].x0)
        for other, (word, _spans) in enumerate(page_lines):
            box = boxes[other]
            if (
                box is not None
                and word.strip().lower() == "in"
                and _same_row(boxes[number], box)
                and -2 <= left - box.x1 <= ICON_MAX_SIZE
            ):
                line_hits[other].append((0, len(word), "url"))


def _survives(text: str, hits: list[tuple[int, int, str]]) -> bool:
    """Whether anything readable is left on a line once its hits are removed."""
    gone = _removed_characters(text, hits)
    return any(ch.isalnum() for i, ch in enumerate(text) if i not in gone)


#: How far a line may sit from a phone or email line, as a multiple of its own
#: height, and still belong to the same block of contact details.
CONTACT_BLOCK_LINE_GAP = 2.5


def _contact_block_lines(
    page_lines: list[tuple[str, list[tuple[int, int, pymupdf.Rect]]]],
    sections: list[str | None],
) -> set[int]:
    """
    Lines sitting in the same block as the candidate's phone or email.

    A sidebar under a large photo puts the contact block well below the top
    slice of page 1, so "Shubham Residency, Surat" under the phone and email
    would never be read as the candidate's address. Beside their own phone and
    email it is, wherever the block sits. Lines in a work or education section,
    or naming an employer or college, are never taken in.
    """
    boxes = _line_boxes(page_lines)
    contact = [
        n
        for n, (text, _spans) in enumerate(page_lines)
        if boxes[n] is not None
        and sections[n] not in ("work", "professional")
        and (EMAIL_RE.search(text) or any(True for _ in _phone_spans(text)))
    ]
    block = set(contact)
    queue = list(contact)
    while queue:
        anchor = boxes[queue.pop()]
        for n, box in enumerate(boxes):
            if n in block or box is None or not _same_column(anchor, box):
                continue
            if sections[n] in ("work", "professional"):
                continue
            if ORGANISATION_RE.search(page_lines[n][0]):
                continue
            reach = CONTACT_BLOCK_LINE_GAP * min(anchor.height, box.height)
            if max(box.y0 - anchor.y1, anchor.y0 - box.y1) <= reach:
                block.add(n)
                queue.append(n)
    return block


#: A candidate's photograph: a raster picture on page 1, in the top half,
#: bigger than an icon, narrower than half the page, roughly portrait or
#: square, and with the many colours of a photo rather than a logo's few.
PHOTO_MIN_SIZE = 45.0
PHOTO_MAX_WIDTH_RATIO = 0.45
PHOTO_MAX_HEIGHT_RATIO = 0.4
PHOTO_TOP_RATIO = 0.5
PHOTO_ASPECT = (0.6, 2.0)  # height / width
PHOTO_MIN_COLOURS = 120
PHOTO_MIN_GREYS = 60


def _load_picture(doc: pymupdf.Document, xref: int) -> pymupdf.Pixmap:
    """
    A picture's pixels, as a copy that is safe to change.

    The library keeps the picture it hands out and gives the same one again, so
    shrinking or painting it would spoil it for everything after.
    """
    pix = pymupdf.Pixmap(doc, xref)
    if pix.colorspace is None:
        return pix  # a mask: one value a dot, never changed in place
    return pymupdf.Pixmap(pix.colorspace, pix.width, pix.height, pix.samples, pix.alpha)


def _looks_photographic(doc: pymupdf.Document, xref: int) -> bool:
    """Whether the picture has a photo's spread of colours, not a logo's few."""
    try:
        pix = _load_picture(doc, xref)
        if pix.colorspace is None:
            return False
        if pix.colorspace.n not in (1, 3):
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
        if pix.alpha:
            pix = pymupdf.Pixmap(pix, 0)
        while pix.width > 96 or pix.height > 96:
            pix.shrink(1)
    except Exception:  # unreadable picture: leave it alone
        return False
    n = pix.n
    data = pix.samples
    if n == 1:
        return len(set(data)) >= PHOTO_MIN_GREYS
    colours = {
        (data[i] & 0xF0, data[i + 1] & 0xF0, data[i + 2] & 0xF0)
        for i in range(0, len(data) - 2, n)
    }
    return len(colours) >= PHOTO_MIN_COLOURS


def _remove_photo(page: pymupdf.Page, report: "RedactionReport") -> None:
    """
    Take the candidate's photograph off page 1.

    The picture itself is swapped for a transparent one, so nothing is painted
    over the text around it and no box is left where it was.
    """
    if page.number != 0:
        return
    area = page.rect
    try:
        images = page.get_images(full=True)
    except Exception:
        return
    for image in images:
        xref = image[0]
        try:
            rects = page.get_image_rects(xref)
        except Exception:  # image geometry is best-effort only
            continue
        photo_rect = None
        for rect in rects:
            rect = rect & area
            if rect.is_empty:
                continue
            width, height = rect.width, rect.height
            if width < PHOTO_MIN_SIZE or height < PHOTO_MIN_SIZE:
                continue
            if width > area.width * PHOTO_MAX_WIDTH_RATIO:
                continue
            if height > area.height * PHOTO_MAX_HEIGHT_RATIO:
                continue
            if not PHOTO_ASPECT[0] <= height / width <= PHOTO_ASPECT[1]:
                continue
            if rect.y0 > area.height * PHOTO_TOP_RATIO:
                continue
            photo_rect = rect
            break
        if photo_rect is not None and _looks_photographic(page.parent, xref):
            try:
                page.delete_image(xref)
                report.add("photo", "Candidate photo")
            except Exception:
                continue
            _remove_photo_frame(page, photo_rect)


#: How far a frame or ring may reach beyond the photo it surrounds.
PHOTO_FRAME_MARGIN = 16.0


def _remove_photo_frame(page: pymupdf.Page, photo: pymupdf.Rect) -> None:
    """
    Take away the border, ring or shadow drawn around a removed photo.

    A frame is vector art centred on the photo and about its size - a box or
    circle outline, or the coloured disc behind a round picture. Anything much
    bigger, such as a sidebar's background, is left alone, and so is the text.
    """
    middle = pymupdf.Point((photo.x0 + photo.x1) / 2, (photo.y0 + photo.y1) / 2)
    box = pymupdf.Rect(photo)
    stroke = 0.0
    found = False
    try:
        drawings = page.get_drawings()
    except Exception:
        return
    for drawing in drawings:
        rect = drawing.get("rect")
        if not rect or rect.is_empty or not rect.contains(middle):
            continue
        if rect.width > photo.width + 2 * PHOTO_FRAME_MARGIN:
            continue
        if rect.height > photo.height + 2 * PHOTO_FRAME_MARGIN:
            continue
        if rect.width < photo.width * 0.6 or rect.height < photo.height * 0.6:
            continue
        box |= rect
        stroke = max(stroke, float(drawing.get("width") or 0))
        found = True
    if not found:
        return
    # MuPDF judges an outline as reaching ten times its thickness past its
    # path (the miter limit), so a ring is only "covered" with that much room.
    # Only art lying wholly inside the box goes; text always stays.
    pad = 2 + 10 * stroke
    box = pymupdf.Rect(box.x0 - pad, box.y0 - pad, box.x1 + pad, box.y1 + pad)
    page.add_redact_annot(box, fill=False)
    options: dict = {
        "images": pymupdf.PDF_REDACT_IMAGE_NONE,
        "graphics": getattr(pymupdf, "PDF_REDACT_LINE_ART_REMOVE_IF_COVERED", 1),
    }
    if hasattr(pymupdf, "PDF_REDACT_TEXT_NONE"):
        options["text"] = pymupdf.PDF_REDACT_TEXT_NONE
    page.apply_redactions(**options)


def _remove_icon_pictures(page: pymupdf.Page, cores: list[pymupdf.Rect]) -> None:
    """
    Take out icons that are pictures by emptying the picture itself.

    Nothing is painted, so a rule or a letter under the picture's clear margin
    is not cut. A picture also used somewhere that stays is left for the
    painted pass.
    """
    gone = {tuple(round(v, 1) for v in core) for core in cores}
    try:
        images = {image[0] for image in page.get_images(full=True)}
        elsewhere = {
            image[0]
            for other in page.parent
            if other.number != page.number
            for image in page.parent.get_page_images(other.number, full=True)
        } if images else set()
        for xref in images - elsewhere:
            rects = page.get_image_rects(xref)
            if rects and all(tuple(round(v, 1) for v in rect) in gone for rect in rects):
                page.delete_image(xref)
    except Exception:  # the painted pass still covers whatever is left
        return


def _needs_paint(
    rect: pymupdf.Rect, pictures: list[pymupdf.Rect], drawings: list[pymupdf.Rect]
) -> bool:
    """
    Whether artwork under a removed detail would still show it.

    A scan or an underline would. The shape the whole detail sits on, and a
    long rule running past it, are part of the page's design and stay.
    """
    if any(rect.intersects(picture) for picture in pictures):
        return True
    long = 2 * ICON_MAX_SIZE
    core = rect + (2, 2, -2, -2) if min(rect.width, rect.height) > 5 else rect
    return any(
        art.x0 < rect.x1 and art.x1 > rect.x0 and art.y0 < rect.y1 and art.y1 > rect.y0
        and not art.contains(core)
        and not (art.height < 3 and art.width > max(long, 1.5 * rect.width))
        and not (art.width < 3 and art.height > max(long, 1.5 * rect.height))
        for art in drawings
    )


def _remove_what_is_left(
    page: pymupdf.Page,
    page_lines: list[tuple[str, list[tuple[int, int, pymupdf.Rect]]]],
    removed: list[set[int]],
) -> None:
    """
    Delete any character of a detail that a trimmed box missed.

    Hiding the contact details comes before the look of the line above, so
    whatever is still there goes with its full box.
    """
    def key(letter: str, rect: pymupdf.Rect) -> tuple[str, int, int]:
        return letter, round(rect.x0), round(rect.y0)

    still = {key(letter, rect) for letter, _font, rect in _page_characters(page)}
    missed = [
        rect
        for (text, spans), gone in zip(page_lines, removed)
        for i, _end, rect in spans
        if i in gone and not text[i].isspace() and key(text[i], rect) in still
    ]
    for rect in missed:
        page.add_redact_annot(rect, fill=False)
    if missed:
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE)


def redact_contacts(doc: pymupdf.Document, candidate_name: str = "") -> RedactionReport:
    """
    Delete contact and personal location details from every page, in place.

    Uses real PDF redaction: `apply_redactions` strips the glyphs out of the
    content stream, so the text cannot be selected or copied back out. Drawing
    a white box would only hide it.
    """
    report = RedactionReport(page_count=doc.page_count)
    protect = candidate_name.strip()
    carried_section: str | None = None

    for page in doc:
        pictures_read = _read_pictures(page)
        if any(sum(ch.isalnum() for ch in t) >= 3 for p in pictures_read for t, _s in p.lines):
            report.pages_read_from_pictures.append(page.number + 1)
        elif not page.get_text().strip():
            report.pages_without_text.append(page.number + 1)

        # Rendered before redaction so we can match the paper colour. dpi=72
        # keeps pixel coordinates identical to PDF points.
        snapshot = page.get_pixmap(dpi=72)
        page_bg = _page_background(snapshot)
        report.page_backgrounds.append(page_bg)

        header_limit = (
            page.rect.height * HEADER_REGION_RATIO if page.number == 0 else 0.0
        )

        # Materialised rather than streamed: an address runs over several lines
        # and only one of them proves it, so the lines have to be seen together.
        page_lines = _join_spread_rows(list(_line_groups(page)))
        typed = [box for box in _line_boxes(page_lines) if box is not None]
        first_read = len(page_lines)
        read_from: list[_Picture] = []
        for picture in pictures_read:
            for text, spans in picture.lines:
                box = _line_boxes([(text, spans)])[0]
                # A scan already made searchable has the same words as text.
                if any((box & other).get_area() > 0.5 * box.get_area() for other in typed):
                    continue
                page_lines.append((text, spans))
                read_from.append(picture)
        geometry = [
            (
                text,
                min((rect.y0 for _s, _e, rect in spans), default=0.0),
                max((rect.y1 for _s, _e, rect in spans), default=0.0),
            )
            for text, spans in page_lines
        ]
        sections, carried_section = _line_sections(page_lines, carried_section)
        number_labels = _address_verdicts(
            page_lines, sections, header_limit, page.number == doc.page_count - 1, protect
        )
        address_block = _address_block_lines(
            geometry, protect, number_labels, _line_boxes(page_lines)
        )
        for number in _address_across_columns(
            page_lines, sections, number_labels, address_block, protect
        ):
            text = page_lines[number][0]
            if "," in text or ADDRESS_WEAK_RE.search(text):
                number_labels[number] = True  # its place names, if any, stay
            else:
                address_block.add(number)
        contact_links = _contact_links(page)
        contact_block = _contact_block_lines(page_lines, sections)

        line_hits: list[list[tuple[int, int, str]]] = []
        for number, (text, spans) in enumerate(page_lines):
            found: list[tuple[int, int, str]] = []
            found += [(m.start(), m.end(), "email") for m in EMAIL_RE.finditer(text)]
            found += [(s, e, "url") for s, e in _url_spans(text)]
            if number >= first_read:
                found += [(m.start(), m.end(), "email") for m in PICTURE_EMAIL_RE.finditer(text)]
            line_top = min(rect.y0 for _s, _e, rect in spans) if spans else 0.0
            ids = _id_spans(
                text,
                personal=sections[number] == "personal"
                or (sections[number] is None and line_top <= header_limit),
            )
            found += [(s, e, "id") for s, e in ids]
            # An Aadhaar number has a phone number's digit count; it is an ID.
            found += [
                (s, e, "phone")
                for s, e in _phone_spans(text)
                if not any(s < ie and e > is_ for is_, ie in ids)
            ]
            found += [
                (s, e, "url")
                for s, e in _social_spans(
                    text, header=line_top <= header_limit, contact_row=bool(found)
                )
                + _link_text_spans(spans, text, contact_links)
                if not (protect and protect.lower() in text[s:e].lower())
            ]

            if number in address_block:
                # A street or door line of a multi-line address: nothing on it
                # is the city, so the whole line goes, but for an area written
                # after the building's name.
                found.append((_after_title(text), _area_on_upper_line(text), "location"))
            else:
                in_header = REDACT_LOCATIONS_EVERYWHERE or line_top <= header_limit
                found += _location_spans(
                    text,
                    protect,
                    header=in_header,
                    labelled=number_labels.get(number),
                    beside_contacts=number in contact_block,
                )

            # An email contains an @ and dots; the URL pattern can also claim
            # part of it. Emails win, so drop overlapping URL/phone hits.
            emails = [(s, e) for s, e, cat in found if cat == "email"]
            kept = [
                (s, e, cat)
                for s, e, cat in found
                if cat == "email" or not any(s < ee and e > es for es, ee in emails)
            ]
            line_hits.append(kept)

        # Labels are judged once every detail is known, because in a table
        # ("Contact Number  : +91 ...") the label and its value are separate
        # lines of text on the same row.
        boxes = _line_boxes(page_lines)
        _wrapped_contacts(page_lines, boxes, line_hits, protect)
        _linkedin_badges(page_lines, boxes, line_hits)
        for number, (text, _spans) in enumerate(page_lines):
            if _protected_spans(text, protect):
                continue
            row = _values_on_row(number, geometry, page_lines)
            below = _value_below(number, boxes)
            if CONTACT_HEADING_RE.match(text):
                # A bare "Contact" / "Address" heading goes wherever it sits -
                # it only ever introduced the details that have been removed.
                # An "Address" label stays while the city beside it does.
                if not (
                    ADDRESS_HEADING_RE.search(text)
                    and any(
                        _survives(page_lines[n][0], line_hits[n])
                        and any(cat == "location" for _s, _e, cat in line_hits[n])
                        for n in row
                    )
                ):
                    line_hits[number].append((0, len(text), "heading"))
            elif BARE_CONTACT_LABEL_RE.match(text) and (
                any(
                    cat in ("email", "phone", "url")
                    for n in row
                    for _s, _e, cat in line_hits[n]
                )
                # Or under it, but only once the whole detail has gone: this
                # word can head anything, and "Email" can sit above "Email
                # Marketing" in a list of skills.
                or (
                    below is not None
                    and any(cat in ("email", "phone", "url") for _s, _e, cat in line_hits[below])
                    and not _survives(page_lines[below][0], line_hits[below])
                )
            ):
                line_hits[number].append((0, len(text), "heading"))
            elif SHORT_ADDRESS_LABEL_RE.match(text):
                # As with "Address" above, it stays while the city beside it does.
                beside_it = [n for n in row if any(c == "location" for _s, _e, c in line_hits[n])]
                under_it = below is not None and any(
                    cat == "location" for _s, _e, cat in line_hits[below]
                )
                if (beside_it and not any(_survives(page_lines[n][0], line_hits[n]) for n in beside_it)) or (
                    not beside_it and under_it
                ):
                    line_hits[number].append((0, len(text), "heading"))
            elif ID_LABEL_ONLY_RE.match(text):
                # "Passport No" in one column and its number in the next.
                values = [
                    n
                    for n in row
                    if ID_VALUE_RE.search(page_lines[n][0]) and _enough_digits(page_lines[n][0])
                ]
                for n in values:
                    line_hits[n].append((0, len(page_lines[n][0]), "id"))
                if values:
                    line_hits[number].append((0, len(text), "heading"))

        targets: list[pymupdf.Rect] = []
        removed = [
            _removed_characters(text, kept)
            for (text, _spans), kept in zip(page_lines, line_hits)
        ]
        _clear_marks_beside(page_lines, boxes, removed)
        picture_targets: dict[int, list[tuple[pymupdf.Rect, bool]]] = {}
        picture_kept: dict[int, list[pymupdf.Rect]] = {}
        for number, ((text, spans), kept, gone) in enumerate(zip(page_lines, line_hits, removed)):
            for start, end, category in kept:
                report.add(category, text[start:end])
            contact = any(cat in ("email", "phone", "url", "heading") for _s, _e, cat in kept)
            if number >= first_read:
                source = id(read_from[number - first_read])
                rest = [ch for i, ch in enumerate(text) if i not in gone and ch.isalnum()]
                if len(rest) >= 3 and len(set(rest)) >= 2:  # "ooo" is an icon misread
                    picture_kept.setdefault(source, []).extend(
                        rect for i, _e, rect in spans if i not in gone and not text[i].isspace()
                    )
            start = None
            for i in range(len(text) + 1):
                if i in gone and start is None:
                    start = i
                elif i not in gone and start is not None:
                    if number >= first_read:
                        picture_targets.setdefault(source, []).extend(
                            (rect, contact) for rect in _rects_for_span(spans, start, i)
                        )
                    else:
                        targets.extend(_rects_for_span(spans, start, i))
                    start = None

        # A contact link's own rectangle counts as a place a detail sat, so an
        # icon is still found when the link was never written out as text.
        chars = _page_characters(page)
        link_rects = [rect for rect, _uri in contact_links]
        runs = _touching_runs(chars)
        letters = _unreadable_letters(chars, runs, targets)
        drawings = [d["rect"] for d in page.get_drawings() if d.get("rect")]
        cores = _contact_icons(
            page,
            targets + link_rects + [rect for found in picture_targets.values() for rect, _c in found],
            chars,
            letters,
            drawings,
            name_is_text=not protect or _squash(protect) in _squash("".join(text for text, _spans in page_lines)),
        )
        cores += [
            rect
            for rect in _icon_only_links(page, link_rects)
            if not any(rect in found for found in cores)
        ]

        # Text that is staying, which no redaction box may reach into.
        # Characters already inside a target are going anyway, and so are the
        # letters drawn on an icon - the "in" on a LinkedIn badge. That takes a
        # word of its own lying wholly on the icon: an icon's picture often has
        # a wide clear margin, and one reaching over the "P" of "Pune" must not
        # take it.
        badge: set[int] = set()
        for run in runs:
            if len(run) <= 3 and all(_mostly_covered(chars[i][2], cores) for i in run):
                badge.update(run)
        staying = [
            (letter, rect)
            for i, (letter, font, rect) in enumerate(chars)
            if not letter.isspace()
            and i not in badge
            and (i in letters or not _is_icon_glyph(letter, font))
            and not _mostly_covered(rect, targets)
        ]
        keepers = [rect for _letter, rect in staying]
        icons = _outermost(
            [box for box in (_safe_icon_box(core, keepers) for core in cores) if box]
        )

        _remove_icon_pictures(page, cores)
        pictures: list[pymupdf.Rect] = []
        if targets or icons:
            for image in page.get_images(full=True):
                try:
                    if min(image[2], image[3]) > 1:  # an emptied one is a single dot
                        pictures.extend(page.get_image_rects(image[0]))
                except Exception:  # image geometry is best-effort only
                    pass
        for rect in targets:
            box = _clear_of_letters(rect, keepers)
            # The text itself is deleted, so paint is only needed where a scan
            # or an underline would still show the detail. It is the
            # surrounding paper's colour rather than a black bar, so the
            # redaction disappears into the CV's own design.
            painted = _needs_paint(rect, pictures, drawings)
            page.add_redact_annot(
                box, fill=_rect_background(snapshot, rect, page_bg) if painted else False
            )

        if targets:
            # Text only on this pass: a redaction box that happens to graze a
            # photograph must not damage it.
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE)
            _remove_what_is_left(page, page_lines[:first_read], removed)

        # The little LinkedIn or GitHub glyph beside a link survives the text
        # being deleted, leaving an icon pointing at nothing, so it goes in a
        # second pass - the only one allowed to touch artwork.
        if icons:
            on_picture = [r for r in icons if any(r.intersects(p) for p in pictures)]
            # An emptied picture must not be cut again: part of it turns black.
            for group, options in (
                (
                    [r for r in icons if r not in on_picture],
                    {**_ICON_REDACT_OPTIONS, "images": pymupdf.PDF_REDACT_IMAGE_NONE},
                ),
                (on_picture, _ICON_REDACT_OPTIONS),
            ):
                for rect in group:
                    painted = _needs_paint(rect, pictures, drawings)
                    page.add_redact_annot(
                        rect, fill=_rect_background(snapshot, rect, page_bg) if painted else False
                    )
                if group:
                    page.apply_redactions(**options)

        for picture in pictures_read:
            boxes_out: list[pymupdf.Rect] = []
            photo = _picture_photo(picture, page)
            if photo is not None and (photo & picture.rect).get_area() > 0.7 * picture.rect.get_area():
                # The picture is the photo and nothing else: it goes whole.
                page.delete_image(picture.xref)
                report.add("photo", "Candidate photo")
                _remove_photo_frame(page, picture.rect)
                picture.sheet.close()
                continue
            if photo is not None:
                boxes_out.append(photo)
                report.add("photo", "Candidate photo")
            found_here = picture_targets.get(id(picture), [])
            kept_here = picture_kept.get(id(picture), [])
            if found_here:
                view = picture.sheet[0].get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False)
                shift = pymupdf.Point(picture.rect.x0, picture.rect.y0)
                near = [rect - (shift.x, shift.y, shift.x, shift.y) for rect in kept_here]
                for rect, contact in found_here:
                    box = rect + (-1.5, -1.5, 1.5, 1.5)
                    box = _grown_over_marks(
                        view, box - (shift.x, shift.y, shift.x, shift.y), near, contact
                    )
                    box = box + (shift.x, shift.y, shift.x, shift.y)
                    boxes_out.append(_clear_of_letters(box, kept_here))
            if boxes_out:
                _erase_in_picture(page, picture, boxes_out)
            picture.sheet.close()

        _remove_photo(page, report)

        # Hyperlinks survive text redaction - a mailto: or LinkedIn href would
        # otherwise still be sitting in the file.
        for link in page.get_links():
            page.delete_link(link)

    doc.set_metadata({})
    doc.del_xml_metadata()
    return report


# ------------------------------------------------------------- branding ----


#: A pixel this close to white, and reachable from the edge of the image, is
#: treated as background rather than part of the logo.
_WHITE_CUTOFF = 238


def _key_out_background(pix: pymupdf.Pixmap) -> bytearray:
    """
    Make the logo's white surround transparent.

    Flood-filled inwards from the border rather than thresholded globally, so
    the white lettering *inside* the logo stays opaque.
    """
    if pix.colorspace is None or pix.colorspace.n != 3:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    if not pix.alpha:
        pix = pymupdf.Pixmap(pix, 1)

    w, h = pix.width, pix.height
    data = bytearray(pix.samples)
    stride = 4

    def is_bg(idx: int) -> bool:
        return (
            data[idx] >= _WHITE_CUTOFF
            and data[idx + 1] >= _WHITE_CUTOFF
            and data[idx + 2] >= _WHITE_CUTOFF
        )

    seen = bytearray(w * h)
    stack = []
    for x in range(w):
        stack.append((x, 0))
        stack.append((x, h - 1))
    for y in range(h):
        stack.append((0, y))
        stack.append((w - 1, y))

    while stack:
        x, y = stack.pop()
        if x < 0 or y < 0 or x >= w or y >= h:
            continue
        flat = y * w + x
        if seen[flat]:
            continue
        seen[flat] = 1
        idx = flat * stride
        if not is_bg(idx):
            continue
        # Zeroed as well as made transparent: MuPDF expects premultiplied RGBA.
        data[idx] = data[idx + 1] = data[idx + 2] = data[idx + 3] = 0
        stack.extend(((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)))

    return data


def _source_pixmap(logo: "str | bytes") -> pymupdf.Pixmap:
    """Load the logo from a path or from raw uploaded bytes."""
    if isinstance(logo, (bytes, bytearray)):
        return pymupdf.Pixmap(io.BytesIO(bytes(logo)))
    return pymupdf.Pixmap(logo)


def _logo_pixmap(logo: "str | bytes") -> pymupdf.Pixmap:
    """The logo with a transparent background, for drawing over any colour."""
    pix = _source_pixmap(logo)
    data = _key_out_background(pix)
    return pymupdf.Pixmap(pymupdf.csRGB, pix.width, pix.height, bytes(data), True)


def _faded_logo(logo: "str | bytes", opacity: float) -> pymupdf.Pixmap:
    """
    The logo as a faint monochrome navy watermark.

    Recoloured rather than merely faded: the full-colour logo stays visually
    loud even at low opacity and fights the CV text for attention. Darker
    parts of the original keep more opacity, so the shape still reads.
    """
    pix = _source_pixmap(logo)
    data = _key_out_background(pix)
    navy = tuple(int(c * 255) for c in NAVY)

    for i in range(0, len(data), 4):
        if not data[i + 3]:
            continue
        lum = (data[i] * 299 + data[i + 1] * 587 + data[i + 2] * 114) // 1000
        data[i], data[i + 1], data[i + 2] = navy
        weight = 0.35 + 0.65 * (1 - lum / 255)
        alpha = int(data[i + 3] * opacity * weight)
        data[i + 3] = alpha
        # MuPDF stores RGBA pixmaps premultiplied; handing it straight colour
        # values renders the wrong hue entirely.
        scale = alpha / 255
        data[i] = int(data[i] * scale)
        data[i + 1] = int(data[i + 1] * scale)
        data[i + 2] = int(data[i + 2] * scale)

    return pymupdf.Pixmap(pymupdf.csRGB, pix.width, pix.height, bytes(data), True)


def _fit(rect: pymupdf.Rect, width: float, height: float) -> pymupdf.Rect:
    """Centre a width x height box inside rect, preserving aspect ratio."""
    scale = min(rect.width / width, rect.height / height)
    w, h = width * scale, height * scale
    x = rect.x0 + (rect.width - w) / 2
    y = rect.y0 + (rect.height - h) / 2
    return pymupdf.Rect(x, y, x + w, y + h)


def _draw_watermark(page: pymupdf.Page, faded: pymupdf.Pixmap) -> None:
    target_width = page.rect.width * WATERMARK_SCALE
    box = _fit(
        pymupdf.Rect(
            page.rect.x0,
            page.rect.y0,
            page.rect.x1,
            page.rect.y1,
        ),
        faded.width,
        faded.height,
    )
    scale = target_width / box.width
    centre = ((box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2)
    half_w = box.width * scale / 2
    half_h = box.height * scale / 2
    rect = pymupdf.Rect(
        centre[0] - half_w, centre[1] - half_h, centre[0] + half_w, centre[1] + half_h
    )
    page.insert_image(rect, pixmap=faded, overlay=True, keep_proportion=True)


def _draw_header_band(
    page: pymupdf.Page, logo: pymupdf.Pixmap, paper: tuple[float, float, float]
) -> None:
    """
    A letterhead strip carrying the logo, closed by a tan rule.

    Filled with the CV's own paper colour rather than white, so it reads as
    part of the candidate's page instead of a banner stuck on top of it.
    """
    band = pymupdf.Rect(0, 0, page.rect.width, HEADER_BAND_HEIGHT)
    page.draw_rect(band, color=None, fill=paper)
    page.draw_line(
        pymupdf.Point(0, HEADER_BAND_HEIGHT),
        pymupdf.Point(page.rect.width, HEADER_BAND_HEIGHT),
        color=TAN,
        width=1.5,
    )

    logo_box = _fit(
        pymupdf.Rect(36, 5, 36 + 110, HEADER_BAND_HEIGHT - 8),
        logo.width,
        logo.height,
    )
    logo_box = pymupdf.Rect(36, logo_box.y0, 36 + logo_box.width, logo_box.y1)
    page.insert_image(logo_box, pixmap=logo, keep_proportion=True)

    page.insert_textbox(
        pymupdf.Rect(page.rect.width - 230, HEADER_BAND_HEIGHT / 2 - 7, page.rect.width - 28, HEADER_BAND_HEIGHT),
        "Presented by Rishi Jobs",
        fontname=FONT_BOLD,
        fontsize=9,
        color=NAVY,
        align=pymupdf.TEXT_ALIGN_RIGHT,
    )


# --------------------------------------------------------- details box ----

#: A hike above this much over the current salary is not printed as a figure.
SALARY_HIKE_THRESHOLD = 0.30

#: Shown in place of an expected salary that exceeds the threshold.
SALARY_AS_PER_NORMS = "As per industry norms"

#: Ceiling on the details box, as a fraction of page height. The recruiter
#: note is usually the long part, so it shrinks to fit rather than pushing the
#: CV itself down into the footer.
DETAILS_MAX_HEIGHT_RATIO = 0.42

_NOTE_SIZES = (10.5, 10, 9.5, 9, 8.5, 8)


#: Salary fields are entered in LPA (lakhs per annum) and nothing else, so
#: the figures stay comparable. Digits with an optional decimal part only.
SALARY_RE = re.compile(r"\d+(?:\.\d+)?")
SALARY_UNIT = "LPA"


def parse_salary(text: str) -> "float | None":
    """The LPA figure, or None when the field is blank or not a plain number."""
    text = text.strip()
    if not text or not SALARY_RE.fullmatch(text):
        return None
    return float(text)


def format_salary(text: str) -> str:
    """How a salary figure appears on the CV."""
    value = parse_salary(text)
    if value is None:
        return text.strip() or "Not specified"
    trimmed = f"{value:g}"
    return f"{trimmed} {SALARY_UNIT}"


#: A current salary that does not apply - a freelancer, say. Printed as is.
SALARY_NA = "N/A"

#: Printed, with no unit, for a current salary of 0.
SALARY_FRESHER = "Fresher"


def is_salary_na(text: str) -> bool:
    return text.strip().upper() == SALARY_NA


def format_current_salary(text: str) -> str:
    """"N/A", "Fresher" for 0, or the figure in LPA."""
    if is_salary_na(text):
        return SALARY_NA
    if parse_salary(text) == 0:
        return SALARY_FRESHER
    return format_salary(text)


#: A notice period typed as a bare number of days ("45").
NOTICE_DAYS_RE = re.compile(r"\d+")


def format_notice_period(text: str) -> str:
    """A bare number of days reads as "45 days"; a preset is shown as picked."""
    text = text.strip()
    if NOTICE_DAYS_RE.fullmatch(text):
        days = int(text)
        return f"{days} day" if days == 1 else f"{days} days"
    return text


def format_person_name(text: str) -> str:
    """
    "PRIYA raman" -> "Priya Raman", whatever case it was typed in.

    Each part of a hyphenated or apostrophised name is capitalised too, so
    "vance-sterling" and "o'brien" come out as "Vance-Sterling" and "O'Brien".
    """
    def cap(part: str) -> str:
        return part[:1].upper() + part[1:].lower()

    return " ".join(
        re.sub(r"[^\-']+", lambda m: cap(m.group()), word) for word in text.split()
    )


#: Joining words that stay small inside a place: "Surat, open to Pune or Vapi".
_SMALL_WORDS = {"and", "or", "to", "of", "in", "at", "near", "for", "from", "but", "the"}


#: Short forms that are written in capitals: "Delhi NCR", "MG Road".
_PLACE_SHORT_FORMS = {
    "NCR", "UP", "MP", "HP", "AP", "TN", "WB", "UK", "USA", "US", "UAE", "KSA",
    "GIDC", "MIDC", "SEZ", "BKC", "MG", "SG", "CG", "SV", "LBS", "HSR", "BTM", "JP",
}


def format_location(text: str) -> str:
    """
    "surat, GUJARAT" -> "Surat, Gujarat": a capital first letter, the rest small.

    Only a known short form typed in capitals keeps them, as in "Delhi NCR".
    """
    text = " ".join(text.split())

    def cap(match: "re.Match[str]") -> str:
        word = match.group()
        if word in _PLACE_SHORT_FORMS:
            return word
        if match.start() and word.lower() in _SMALL_WORDS:
            return word.lower()
        return word[:1].upper() + word[1:].lower()

    return re.sub(r"(?<![\w'’])[^\W\d_]+", cap, text)


def is_above_norm(current: str, expected: str) -> bool:
    """True when the expected salary is more than 30% above the current one."""
    current_value = parse_salary(current)
    expected_value = parse_salary(expected)
    if not current_value or expected_value is None:
        return False
    return expected_value > current_value * (1 + SALARY_HIKE_THRESHOLD)


def is_below_current(current: str, expected: str) -> bool:
    """True when the expected salary is less than the current one."""
    current_value = parse_salary(current)
    expected_value = parse_salary(expected)
    if not current_value or expected_value is None:
        return False
    return expected_value < current_value


@dataclass
class CvDetails:
    candidate_name: str
    current_location: str = ""
    current_salary: str = ""
    expected_salary: str = ""
    notice_period: str = ""
    recruiter_note: str = ""
    job_title: str = ""

    @classmethod
    def from_dict(cls, payload: dict) -> "CvDetails":
        """
        Every field except the expected salary is required. The name is put into title case, and a
        notice period given as a bare number of days gets "days" added.
        """
        errors = []
        name = format_person_name(str(payload.get("candidate_name", "")))
        if not name:
            errors.append("Candidate name is required.")

        job_title = " ".join(str(payload.get("job_title", "")).split())
        if not job_title:
            errors.append("Job title is required.")

        location = format_location(str(payload.get("current_location", "")))
        if not location:
            errors.append("Current location is required.")

        salaries = {}
        for key, label in (
            ("current_salary", "Current salary"),
            ("expected_salary", "Expected salary"),
        ):
            raw = str(payload.get(key, "")).strip()
            if key == "current_salary" and is_salary_na(raw):
                raw = SALARY_NA
            elif not raw and key == "expected_salary":
                pass  # optional - printed as "As per industry norms"
            elif not raw:
                errors.append(f"{label} is required.")
            elif not SALARY_RE.fullmatch(raw):
                errors.append(
                    f"{label} must be a number in {SALARY_UNIT} - digits only, "
                    "with an optional decimal point (e.g. 18 or 18.5)."
                )
            salaries[key] = raw

        notice = format_notice_period(str(payload.get("notice_period", "")))
        if not notice:
            errors.append("Notice period is required.")

        note = str(payload.get("recruiter_note", "")).strip()
        if not note:
            errors.append("A recruiter note is required.")
        elif note[0].islower():
            note = note[0].upper() + note[1:]

        if errors:
            raise ValueError(errors)
        return cls(
            candidate_name=name,
            current_location=location,
            current_salary=salaries["current_salary"],
            expected_salary=salaries["expected_salary"],
            notice_period=notice,
            recruiter_note=note,
            job_title=job_title,
        )

    @property
    def expected_salary_display(self) -> str:
        """
        The expected salary as it should appear on the branded CV: "24 LPA",
        or "As per industry norms" (no unit) when it breaks the 30% rule or is
        less than the current salary.

        Blank reads as "As per industry norms" as well - the field is optional.
        """
        if (
            not self.expected_salary
            or is_above_norm(self.current_salary, self.expected_salary)
            or is_below_current(self.current_salary, self.expected_salary)
        ):
            return SALARY_AS_PER_NORMS
        return format_salary(self.expected_salary)

    def columns(self) -> list[tuple[str, str]]:
        return [
            ("Current Location", self.current_location),
            ("Current Salary", format_current_salary(self.current_salary)),
            ("Expected Salary", self.expected_salary_display),
            ("Notice Period", self.notice_period or "Not specified"),
        ]


def _measure(
    size: pymupdf.Rect, rect: pymupdf.Rect, text: str, fontsize: float, bold: bool = False
) -> float:
    """
    Height the text actually needs, measured on a throwaway page.

    The scratch page gets its own Typeface: fonts are registered per page, so
    measuring with the real page's font name would silently miss.
    """
    scratch = pymupdf.open()
    try:
        page = scratch.new_page(width=size.width, height=size.height)
        type_ = Typeface(page)
        leftover = page.insert_textbox(
            rect,
            type_.text(text),
            fontname=type_.bold if bold else type_.regular,
            fontsize=fontsize,
        )
        if leftover < 0:  # did not fit at all
            return rect.height
        return rect.height - leftover
    finally:
        scratch.close()


def _fits(size: pymupdf.Rect, rect: pymupdf.Rect, text: str, fontsize: float) -> bool:
    """Whether the text can be drawn in the rect at all."""
    scratch = pymupdf.open()
    try:
        page = scratch.new_page(width=size.width, height=size.height)
        type_ = Typeface(page)
        return (
            page.insert_textbox(
                rect, type_.text(text), fontname=type_.regular, fontsize=fontsize
            )
            >= 0
        )
    finally:
        scratch.close()


def _truncate_to_fit(
    size: pymupdf.Rect, rect: pymupdf.Rect, text: str, fontsize: float
) -> tuple[str, bool]:
    """
    Cut the text at a word boundary until it fits, and say whether it was cut.

    PyMuPDF draws *nothing* when a textbox overflows, so an over-long recruiter
    note would otherwise vanish and leave an empty panel on the CV.
    """
    if _fits(size, rect, text, fontsize):
        return text, False

    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if _fits(size, rect, text[:middle].rstrip() + " ...", fontsize):
            low = middle
        else:
            high = middle - 1

    cut = text[:low].rstrip()
    spaced = cut.rsplit(" ", 1)
    if len(spaced) == 2 and len(spaced[0]) > 40:
        cut = spaced[0]
    return cut.rstrip(" ,;:.") + " ...", True


def _draw_details_box(
    page: pymupdf.Page, details: CvDetails, type_: Typeface, top: float
) -> tuple[float, bool]:
    """
    Draw the recruiter's details on the CV page itself and return its bottom.

    Laid out as a single row of four columns - current location, current
    salary, expected salary, notice period - with the recruiter note on its own full-width row
    underneath, since the note is normally far longer than the rest.
    """
    size = page.rect
    margin = 38.0
    pad = 16.0
    strip_height = 20.0

    box = pymupdf.Rect(margin, top, size.width - margin, top + 10)
    inner_width = box.width - 2 * pad

    # --- measure first, so the panel can be drawn behind the text ----------
    columns = details.columns()
    column_width = inner_width / len(columns)
    value_width = column_width - 12

    value_height = max(
        _measure(size, pymupdf.Rect(0, 0, value_width, 60), value, 11.5, bold=True)
        for _label, value in columns
    )
    columns_height = 11 + value_height + 6

    note_size = _NOTE_SIZES[0]
    note_height = 0.0
    if details.recruiter_note:
        budget = size.height * DETAILS_MAX_HEIGHT_RATIO - (
            strip_height + pad + columns_height + 28 + pad
        )
        for candidate_size in _NOTE_SIZES:
            note_size = candidate_size
            note_height = _measure(
                size,
                pymupdf.Rect(0, 0, inner_width, size.height),
                details.recruiter_note,
                candidate_size,
            )
            if note_height <= budget:
                break
        note_height = min(note_height, max(budget, 30.0)) + 14  # label above it

    total = strip_height + pad + columns_height + (note_height + 14 if note_height else 0) + pad
    box = pymupdf.Rect(box.x0, top, box.x1, top + total)

    # --- draw --------------------------------------------------------------
    page.draw_rect(box, color=(0.84, 0.84, 0.86), fill=(0.98, 0.98, 0.99), width=0.7)
    page.draw_rect(
        pymupdf.Rect(box.x0, box.y0, box.x1, box.y0 + strip_height), color=None, fill=NAVY
    )
    page.insert_textbox(
        pymupdf.Rect(box.x0 + pad, box.y0 + 5.5, box.x1 - pad, box.y0 + strip_height),
        "CANDIDATE DETAILS",
        fontname=type_.bold,
        fontsize=8.5,
        color=TAN,
    )

    cursor = box.y0 + strip_height + pad
    for index, (label, value) in enumerate(columns):
        x = box.x0 + pad + index * column_width
        if index:
            page.draw_line(
                pymupdf.Point(x - 6, cursor - 2),
                pymupdf.Point(x - 6, cursor + columns_height - 4),
                color=(0.87, 0.87, 0.89),
                width=0.7,
            )
        page.insert_textbox(
            pymupdf.Rect(x, cursor, x + value_width, cursor + 12),
            label.upper(),
            fontname=type_.bold,
            fontsize=7.5,
            color=(0.45, 0.45, 0.5),
        )
        page.insert_textbox(
            pymupdf.Rect(x, cursor + 11, x + value_width, cursor + 11 + value_height + 4),
            type_.text(value),
            fontname=type_.bold,
            fontsize=11.5,
            color=NAVY,
        )
    cursor += columns_height

    truncated = False
    if note_height:
        page.draw_line(
            pymupdf.Point(box.x0 + pad, cursor + 2),
            pymupdf.Point(box.x1 - pad, cursor + 2),
            color=(0.87, 0.87, 0.89),
            width=0.7,
        )
        cursor += 14
        page.insert_textbox(
            pymupdf.Rect(box.x0 + pad, cursor, box.x1 - pad, cursor + 12),
            "RECRUITER NOTE",
            fontname=type_.bold,
            fontsize=7.5,
            color=(0.45, 0.45, 0.5),
        )
        note_rect = pymupdf.Rect(box.x0 + pad, cursor + 14, box.x1 - pad, box.y1 - 4)
        note_text, truncated = _truncate_to_fit(
            size, note_rect, details.recruiter_note, note_size
        )
        page.insert_textbox(
            note_rect,
            type_.text(note_text),
            fontname=type_.regular,
            fontsize=note_size,
            color=INK,
        )

    return box.y1, truncated


# -------------------------------------------------------------- pipeline ---


@dataclass
class _Layout:
    """Where the next piece of CV goes, carried across every source page."""

    out: pymupdf.Document
    papers: list
    page: "pymupdf.Page | None" = None
    out_y: float = 0.0
    sheets: int = 0


def _flow_page(
    layout: _Layout,
    src: pymupdf.Document,
    src_page: pymupdf.Page,
    paper: tuple[float, float, float],
    is_first: bool,
    box_bottom: float,
) -> None:
    """
    Lay one source page out, continuing wherever the last one finished.

    The page is placed as a series of content runs rather than in one piece,
    which does two things: an oversized gap between runs - the hole left where
    a contact block used to be - is squeezed back to MAX_CONTENT_GAP, and a
    page break lands between runs instead of through a line of text.

    The sheet in progress carries over, so a source page that overruns by a few
    lines no longer leaves most of a sheet blank before the next one starts.
    """
    out = layout.out
    papers = layout.papers
    size = src_page.rect
    segments = _content_segments(src_page)

    if not segments:
        # Nothing measurable on the sheet - an image-only page, or a genuinely
        # blank one. Place it once, whole, rather than splitting empty space.
        page = out.new_page(width=size.width, height=size.height)
        page.draw_rect(page.rect, color=None, fill=paper)
        papers.append(paper)
        layout.sheets += 1
        layout.page = None  # it fills its own sheet; the next page starts clean
        top = box_bottom if is_first else HEADER_BAND_HEIGHT + CONTENT_TOP_GAP
        # Scaled to fit rather than split: there is no text to break between,
        # and clipping a scanned page would lose whatever is at the bottom of
        # it. SHRINK_TOLERANCE does not apply for that reason.
        plain = min(1.0, (size.y1 - top) / size.height)
        placed = size.width * plain
        page.show_pdf_page(
            pymupdf.Rect(
                (size.width - placed) / 2,
                top,
                (size.width - placed) / 2 + placed,
                top + size.height * plain,
            ),
            src,
            src_page.number,
        )
        return

    gaps = [
        min(segments[i][0] - segments[i - 1][1], MAX_CONTENT_GAP)
        for i in range(1, len(segments))
    ]

    used = sum(end - start for start, end in segments) + sum(gaps)
    first_top = box_bottom if is_first else HEADER_BAND_HEIGHT + CONTENT_TOP_GAP
    scale = _content_scale(size, first_top, used)

    width = size.width * scale
    left = (size.width - width) / 2
    fresh_top = HEADER_BAND_HEIGHT + CONTINUATION_TOP_GAP
    fresh_available = size.y1 - fresh_top

    # Carry on down the sheet already in progress when a useful amount of it is
    # still free; otherwise leave it and start clean.
    if layout.page is not None:
        if size.y1 - layout.out_y >= SOURCE_PAGE_MIN_SPACE:
            layout.out_y += SOURCE_PAGE_GAP
        else:
            layout.page = None

    def start_page():
        layout.page = out.new_page(width=size.width, height=size.height)
        layout.page.draw_rect(layout.page.rect, color=None, fill=paper)
        papers.append(paper)
        layout.out_y = first_top if layout.sheets == 0 else fresh_top
        layout.sheets += 1

    for index, (segment_start, segment_end) in enumerate(segments):
        if layout.page is not None and index:
            # Keep a run whole where it would otherwise be split, but only when
            # it fits on a page of its own and little of this sheet is wasted.
            # A run can be most of a page long, so moving it from higher up
            # would leave the sheet nearly blank; that one splits between lines.
            scaled = (segment_end - segment_start) * scale
            if (
                layout.out_y + gaps[index - 1] * scale + scaled > size.y1
                and scaled <= fresh_available
                and size.y1 - layout.out_y < SOURCE_PAGE_MIN_SPACE
            ):
                layout.page = None
            else:
                layout.out_y += gaps[index - 1] * scale

        cursor = segment_start
        remaining = segment_end - cursor
        while remaining > 0.5:
            if layout.page is None:
                start_page()

            available = size.y1 - layout.out_y
            # Too little room left to be worth using - carry on overleaf. Only
            # when something already sits above, so a freshly started sheet is
            # never abandoned and the loop always makes progress.
            if available < BLANK_PAGE_TOLERANCE and layout.out_y > fresh_top:
                layout.page = None
                continue

            part = min(remaining, available / scale)
            if part < remaining - 0.5:
                part = _safe_split(src_page, cursor, part)

            layout.page.show_pdf_page(
                pymupdf.Rect(
                    left, layout.out_y, left + width, layout.out_y + part * scale
                ),
                src,
                src_page.number,
                clip=pymupdf.Rect(size.x0, cursor, size.x1, cursor + part),
            )

            layout.out_y += part * scale
            cursor += part
            remaining -= part
            if remaining > 0.5:
                layout.page = None  # the rest carries on overleaf

    if layout.sheets == 0:
        start_page()  # an empty source page still gets a sheet


def _details_box_height(size: pymupdf.Rect, details: CvDetails) -> float:
    """Height the details box will take, measured on a throwaway page."""
    scratch = pymupdf.open()
    try:
        page = scratch.new_page(width=size.width, height=size.height)
        return _draw_details_box(page, details, Typeface(page), 0.0)[0]
    finally:
        scratch.close()


def _picture_bands(page: pymupdf.Page, rect: pymupdf.Rect) -> list[list[float]]:
    """
    The rows of a picture that show something, top to bottom.

    A heading made as one picture has a large hole once the photo in it is
    gone; the blank rows are left out so that the hole closes like any other.
    """
    area = rect & page.rect
    if area.is_empty or area.height < 2 * MAX_CONTENT_GAP:
        return [[rect.y0, rect.y1]]
    pix = page.get_pixmap(clip=area, colorspace=pymupdf.csGRAY, alpha=False)
    paper = round(sum(v * w for v, w in zip(_page_background(page.get_pixmap()), (0.3, 0.59, 0.11))) * 255)
    data, stride = pix.samples, pix.stride
    bands: list[list[float]] = []
    for y in range(pix.height):
        row = data[y * stride : (y + 1) * stride]
        if max(row) - min(row) <= 6 and abs(row[0] - paper) <= 6:
            continue
        at = pix.y + y
        if bands and at - bands[-1][1] <= 1:
            bands[-1][1] = at + 1
        else:
            bands.append([at, at + 1])
    # A little room, so a thin rule at the edge of a band is not cut off.
    return [[max(rect.y0, top - 1.5), min(rect.y1, end + 1.5)] for top, end in bands]


def _content_bottom(page: pymupdf.Page) -> float:
    """
    How far down the page the CV's content actually reaches.

    Measured rather than assumed, so a half-empty page does not drag a sheet of
    blank paper along behind it. Full-page fills and images are skipped: a CV
    printed on cream stock has a background rectangle covering the whole page,
    which would otherwise make every CV look full to the last millimetre.
    """
    page_area = page.rect.width * page.rect.height
    bottom = page.rect.y0

    for word in page.get_text("words"):
        bottom = max(bottom, word[3])

    for drawing in page.get_drawings():
        rect = drawing.get("rect")
        if rect and rect.width * rect.height < page_area * 0.9:
            bottom = max(bottom, rect.y1)

    try:
        for image in page.get_images(full=True):
            for rect in page.get_image_rects(image[0]):
                if rect.width * rect.height < page_area * 0.9:
                    bottom = max(bottom, rect.y1)
    except Exception:  # image geometry is best-effort only
        pass

    if bottom <= page.rect.y0 + 1:
        return page.rect.y1  # nothing measurable - treat the page as full
    return min(bottom + 2, page.rect.y1)


def _content_segments(page: pymupdf.Page) -> list[tuple[float, float]]:
    """
    Contiguous runs of content, top to bottom.

    Runs are separated only where the page is empty for more than
    MAX_CONTENT_GAP, so ordinary line and section spacing stays inside a run
    and is reproduced exactly. The gaps between runs are the ones worth
    closing. Full-page background fills are ignored, as in _content_bottom.
    """
    page_area = page.rect.width * page.rect.height
    spans: list[list[float]] = [[word[1], word[3]] for word in page.get_text("words")]

    for drawing in page.get_drawings():
        rect = drawing.get("rect")
        if rect and rect.width * rect.height < page_area * 0.9:
            spans.append([rect.y0, rect.y1])

    try:
        for image in page.get_images(full=True):
            for rect in page.get_image_rects(image[0]):
                if rect.width * rect.height < page_area * 0.9:
                    spans.extend(_picture_bands(page, rect))
    except Exception:  # image geometry is best-effort only
        pass

    # Only what is on the page counts. PDFs exported from Word / Canva often
    # carry shapes, text boxes or images that sit partly or wholly off the
    # page; a run measured there would ask for a band of the page that does
    # not exist ("clip must be finite and not empty").
    top, bottom = page.rect.y0, page.rect.y1
    spans = [[max(start, top), min(end, bottom)] for start, end in spans if end > top and start < bottom]

    if not spans:
        return []

    spans.sort()
    merged = [spans[0]]
    for start, end in spans[1:]:
        if start <= merged[-1][1] + MAX_CONTENT_GAP:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(start, end) for start, end in merged]


def _content_scale(size: pymupdf.Rect, content_top: float, used: float) -> float:
    """
    How much to scale the CV's own content.

    `used` is how far the content actually reaches, so a page with room to
    spare simply fits. Otherwise the CV is only shrunk when that costs almost
    nothing - a page is kept at full size and allowed to run onto a second
    sheet instead, because shrinking a whole CV to clear the details box
    leaves the text too small to read.
    """
    available = size.height - content_top
    if used <= available:
        return 1.0
    fit = min(1.0, available / used)
    return fit if fit >= SHRINK_TOLERANCE else 1.0


def _empty_row_above(src_page: pymupdf.Page, floor: float, limit: float, words: list) -> "float | None":
    """
    The lowest row between floor and limit with nothing printed across it.

    Read from the rendered page, as a word's box says little about where its
    letters are: fonts differ, and pictures and rules have no words at all. A
    row counts as empty when it is identical to the rows either side, so a
    coloured sidebar or tinted paper still leaves empty rows while a line of
    text, which changes from row to row, does not.
    """
    zoom = 4
    clip = pymupdf.Rect(src_page.rect.x0, floor, src_page.rect.x1, limit)
    if clip.is_empty:
        return None
    pix = src_page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY, alpha=False, clip=clip)
    samples, stride = pix.samples, pix.stride
    rows = [samples[y * stride : (y + 1) * stride] for y in range(pix.height)]
    for y in range(pix.height - 2, 0, -1):
        if rows[y - 1] == rows[y] == rows[y + 1]:
            at = (pix.y + y) / zoom
            # Down the middle of a word is never a gap: a line of only tall
            # strokes can look the same from one row to the next.
            if floor <= at <= limit and not any(top < at < bottom for top, bottom in words):
                return at
    return None


def _safe_split(src_page: pymupdf.Page, top: float, height: float) -> float:
    """
    Trim a band so it ends between two lines of text, never through one.

    Splitting a page at a fixed height would cut a row of text in half, leaving
    its top on one page and its bottom on the next.
    """
    limit = top + height
    # A word's box is the font's full line height, taller than the letters. On
    # tightly set lines the boxes touch or overlap, so only their middles count.
    words = [
        (w[1] + (w[3] - w[1]) * WORD_BOX_INSET, w[3] - (w[3] - w[1]) * WORD_BOX_INSET)
        for w in src_page.get_text("words")
        if w[3] > top and w[1] < limit
    ]
    floor = top + height * 0.35  # never shave off more than this

    empty = _empty_row_above(src_page, floor, limit, words)
    if empty is not None:
        return empty - top

    # Nothing clearly empty, such as a picture behind the text: go by the words.
    boundary = limit
    for _attempt in range(200):
        crossing = [word for word in words if word[0] < boundary < word[1]]
        if not crossing:
            break
        highest = min(word[0] for word in crossing)
        if highest <= floor:
            return height  # too crowded to split cleanly; take the straight cut
        boundary = highest

    return max(boundary - top, height * 0.35)


def generate_branded_cv(
    pdf_bytes: bytes,
    details: CvDetails,
    logo: "str | bytes" = LOGO_PATH,
    watermark: bool = True,
) -> tuple[bytes, RedactionReport]:
    """
    Redact, brand and return the finished CV plus a report of what went.

    watermark=False leaves the faint logo off - the Word copy is made from
    that, because Word turns the watermark into a solid picture that pushes
    the text around.
    """
    try:
        src = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except Exception:
        raise ValueError("That file could not be read as a PDF.")
    try:
        if src.needs_pass:
            raise ValueError("This PDF is password protected - please supply an unlocked copy.")
        if src.page_count == 0:
            raise ValueError("This PDF has no pages.")

        report = redact_contacts(src, details.candidate_name)

        out = pymupdf.open()
        try:
            crest = _logo_pixmap(logo)
            faded = _faded_logo(logo, WATERMARK_OPACITY)

            gap = 10.0
            box_top = HEADER_BAND_HEIGHT + gap
            # Measured up front: the CV has to be placed below the box, but the
            # box is drawn last so it sits over the watermark cleanly.
            box_height = _details_box_height(src[0].rect, details)

            papers: list[tuple[float, float, float]] = []
            layout = _Layout(out=out, papers=papers)
            for src_page in src:
                paper = (
                    report.page_backgrounds[src_page.number]
                    if src_page.number < len(report.page_backgrounds)
                    else WHITE
                )
                _flow_page(
                    layout,
                    src,
                    src_page,
                    paper,
                    is_first=src_page.number == 0,
                    box_bottom=box_top + box_height + gap,
                )

            # Decoration happens once every page's content is in place: the
            # watermark sits over the CV, and the details box over both.
            for index, page in enumerate(out):
                if watermark:
                    _draw_watermark(page, faded)
                if HEADER_BAND_HEIGHT > 0:
                    _draw_header_band(page, crest, papers[index])

            _bottom, report.note_truncated = _draw_details_box(
                out[0], details, Typeface(out[0]), box_top
            )

            out.set_metadata(
                {
                    "title": f"{details.candidate_name} - CV (Rishi Jobs)",
                    "producer": "Rishi Jobs CV Tool",
                }
            )
            buffer = io.BytesIO()
            out.save(buffer, garbage=4, deflate=True)
            return buffer.getvalue(), report
        finally:
            out.close()
    finally:
        src.close()


#: Lines that are a document title rather than somebody's name.
_NOT_A_NAME = {
    "cv",
    "resume",
    "résumé",
    "curriculum",
    "vitae",
    "biodata",
    "confidential",
    # section headings, which are often the largest text after the name
    "profile",
    "summary",
    "objective",
    "experience",
    "education",
    "skills",
    "projects",
    "certifications",
    "achievements",
    "employment",
    "work",
    "career",
    "contact",
    "personal",
    "references",
    "languages",
    "interests",
    "hobbies",
    "declaration",
    "qualifications",
    "training",
    "awards",
    "publications",
}


def _looks_like_a_name(text: str) -> bool:
    if not 2 <= len(text) <= 60:
        return False
    if any(ch.isdigit() for ch in text) or "@" in text:
        return False
    words = [w for w in re.split(r"\s+", text.strip()) if w]
    if not 1 <= len(words) <= 5:
        return False
    if any(word.strip(".,").lower() in _NOT_A_NAME for word in words):
        return False
    return all(re.fullmatch(r"[A-Za-z][A-Za-z.'\-]*", word) for word in words)


def guess_candidate_name(pdf_bytes: bytes) -> str:
    """
    Best guess at the candidate's name, for pre-filling the form.

    Takes the largest piece of text in the top third of page 1, which is where
    virtually every CV puts the name. Returns "" when nothing looks right - the
    recruiter can always type it.
    """
    try:
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except Exception:
        return ""
    try:
        if doc.needs_pass or doc.page_count == 0:
            return ""
        page = doc[0]
        limit = page.rect.y0 + page.rect.height * 0.33

        best_size, best_top, best_text = 0.0, 0.0, ""
        for block in page.get_text("dict").get("blocks", []):
            for line in block.get("lines", []):
                spans = line.get("spans", [])
                text = "".join(span["text"] for span in spans).strip()
                top = line["bbox"][1]
                if not text or top > limit:
                    continue
                if not _looks_like_a_name(text):
                    continue
                size = max(span["size"] for span in spans)
                if size > best_size + 0.5 or (abs(size - best_size) <= 0.5 and top < best_top):
                    best_size, best_top, best_text = size, top, text

        if not best_text:
            return ""
        # Plenty of CVs set the name in capitals; title case reads better in
        # the form and in the file name.
        if best_text.isupper():
            best_text = " ".join(
                "-".join(part.capitalize() for part in word.split("-"))
                for word in best_text.split()
            )
        return best_text
    finally:
        doc.close()


def cv_filename(details: CvDetails, extension: str = "pdf") -> str:
    """<Name>_<Surname>_<Job_Title>_RishiJobs.<extension>"""
    def safe(text: str) -> str:
        return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")

    parts = [safe(details.candidate_name) or "Candidate", safe(details.job_title), "RishiJobs"]
    return "_".join(p for p in parts if p) + f".{extension}"


def generate_branded_docx(pdf_bytes: bytes, details: CvDetails) -> bytes:
    """
    An editable Word copy of the finished CV.

    Converted from the branded PDF rather than rebuilt, so it carries the same
    redactions, details box and header. The watermark is left off: Word turns
    it into a solid picture that pushes the text onto extra pages. The layout
    is a close approximation - Word reflows text - so it is offered alongside
    the PDF, not instead.
    """
    branded, _report = generate_branded_cv(pdf_bytes, details, watermark=False)
    # Imported here: it is slow to load and only needed when a Word copy is asked for.
    from pdf2docx import Converter

    converter = Converter(stream=branded)
    try:
        buffer = io.BytesIO()
        converter.convert(buffer)
        return buffer.getvalue()
    finally:
        converter.close()
