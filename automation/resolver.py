"""Turn a user's profile + answer bank into values for Workday form fields.

Order of precedence for a field:
  1. a known standard key (``formField-legalName--firstName`` ...)           -> profile
  2. a question whose wording matches a rule (sponsorship, relocation ...)    -> profile.questions
  3. a previously answered question in the answer bank (fuzzy text match)
  4. nothing -> None: the run pauses and asks the user (only if the field is required)
"""
from __future__ import annotations

import difflib
import re

from workday.forms import FieldInfo, Multi

YES = ["Yes"]
NO = ["No"]
DECLINE = ["I do not wish to answer", "I don't wish to answer", "I do not want to answer", "Decline to self identify",
           "Decline to Self Identify", "Prefer not to say", "Prefer not to answer", "Decline", "Not declared",
           "I choose not to disclose", "Choose not to disclose", "Not Disclosed"]


def norm_question(text: str) -> str:
    t = re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower())
    return re.sub(r"\s+", " ", t).strip()


def yesno(b) -> list[str]:
    return YES if b else NO


class ProfileResolver:
    def __init__(self, profile: dict, resume_path: str | None, bank: list[dict], company_hints: list[str] | None = None):
        self.p = profile
        self.resume_path = resume_path
        self.bank = bank  # [{question, norm_question, answer}]
        self.company_hints = company_hints or []   # tenant / company names: "have you worked for <company>?"
        self.skipped: dict[str, set[int]] = {}      # section -> profile entries the user skipped during this run

    # ---- 1. standard keys -------------------------------------------------------------
    def by_key(self, f: FieldInfo):
        p = self.p
        k = f.key
        per, con, adr, app = p["personal"], p["contact"], p["address"], p["application"]
        table = {
            "legalName--title": per["prefix"], "legalName--firstName": per["first_name"],
            "legalName--middleName": per["middle_name"], "legalName--lastName": per["last_name"],
            "addressLine1": adr["line1"], "addressLine2": adr["line2"], "addressLine3": adr["line3"],
            "city": adr["city"], "postalCode": adr["postal_code"], "countryRegion": adr["state"],
            "country": adr["country"], "emailAddress": con["email"], "phoneNumber": con["phone_number"],
            "extension": con["phone_extension"],
        }
        if k in table:
            return table[k] or None
        if k == "phoneType":
            # tenants word this differently: Mobile, Cell, Cellular, Home Cellular, Personal Mobile ...
            kinds = {"mobile": ["Mobile", "Cell", "Cellular", "Mobile Phone", "Cell Phone", "Home Cellular", "Personal Mobile"],
                     "home": ["Home", "Home Phone", "Personal"], "work": ["Work", "Business", "Office", "Work Phone"]}
            mine = (con["phone_type"] or "Mobile").strip()
            return [mine, *kinds.get(mine.lower(), kinds["mobile"])]
        if k == "countryPhoneCode":
            code = con["phone_country_code"] or "India (+91)"
            return [code, code.split(" ")[0]]
        if k == "source":
            return [x for x in (app["how_did_you_hear"], "LinkedIn", "Job Board", "Social Media", "Internet", "Other") if x]
        if k == "candidateIsPreviousWorker":
            return yesno(app["previously_worked"])
        if k == "acceptTermsAndAgreements":
            return True
        if k in ("preferredCheck", "firstNameLocal", "lastNameLocal") or "Local" in k:
            return None
        return self.by_section(f)

    # ---- 1b. repeatable sections (work experience, education, ...) --------------------------
    DEGREE_SYNONYMS = {
        "bachelor": ["Bachelor", "Bachelors", "Bachelor's", "B.Tech", "B.E", "B.Eng", "BS", "B.Sc", "BSc", "B.A"],
        "master": ["Master", "Masters", "Master's", "M.Tech", "M.E", "M.Eng", "MS", "M.Sc", "MSc", "M.A", "MBA"],
        "phd": ["Doctor", "PhD", "Doctorate"], "diploma": ["Diploma"],
    }

    def _section_list(self, section: str) -> list:
        p = self.p
        return {"Work Experience": p["work_experience"], "Education": p["education"], "Certifications": p["certifications"],
                "Languages": p["languages"], "Websites": [u for u in p["links"].values() if u]}[section]

    def _live(self, section: str) -> list:
        """The profile's entries for a section, minus any the user chose to skip during this run."""
        gone = self.skipped.get(section, ())
        return [e for j, e in enumerate(self._section_list(section)) if j not in gone]

    def skip_entry(self, section: str, occ: int) -> None:
        """The user skipped the ``occ``-th entry Workday currently shows for ``section`` (it could not be filled and
        was removed): the entries after it move up, so later fields must map to the next profile entry."""
        gone = self.skipped.setdefault(section, set())
        live = [j for j in range(len(self._section_list(section))) if j not in gone]
        if occ < len(live):
            gone.add(live[occ])

    def by_section(self, f: FieldInfo):
        p, i, k = self.p, f.occ, f.key
        nth = lambda section: (self._live(section)[i] if i < len(self._live(section)) else None)
        if k in ("jobTitle", "companyName", "location", "currentlyWorkHere", "startDate", "endDate", "roleDescription"):
            e = nth("Work Experience")
            if not e:
                return None
            if k == "currentlyWorkHere":
                return True if e.get("current") else None
            if k == "endDate" and e.get("current"):
                return None
            return {"jobTitle": e.get("title"), "companyName": e.get("company"), "location": e.get("location"),
                    "startDate": e.get("start"), "endDate": e.get("end"),
                    "roleDescription": e.get("description")}[k] or None
        if k in ("schoolName", "school", "degree", "fieldOfStudy", "gradeAverage", "firstYearAttended", "lastYearAttended"):
            e = nth("Education")
            if not e:
                return None
            if k == "degree":
                d = (e.get("degree") or "").strip()
                if not d:
                    return None
                low = d.lower()
                flat = lambda x: re.sub(r"[^a-z0-9]", "", x.lower())
                extra = next((v for key, v in self.DEGREE_SYNONYMS.items()
                              if key in low or flat(low) in [flat(x) for x in v]), [])
                return [d, *extra]
            if k == "fieldOfStudy":
                return [e["field_of_study"]] if e.get("field_of_study") else None
            return {"schoolName": e.get("school"), "school": e.get("school"), "gradeAverage": e.get("gpa"),
                    "firstYearAttended": e.get("start_year"), "lastYearAttended": e.get("end_year")}[k] or None
        if k == "language":
            e = nth("Languages")
            return [e["language"]] if e and e.get("language") else None
        if k in ("certification", "certificationNumber", "issuedDate", "expirationDate"):
            e = nth("Certifications")
            if not e:
                return None
            v = {"certification": e.get("name"), "certificationNumber": e.get("number"),
                 "issuedDate": e.get("issued"), "expirationDate": e.get("expires")}[k]
            return ([v] if k == "certification" else v) if v else None
        if k == "url":
            urls = self._live("Websites")
            return urls[i] if i < len(urls) else None
        if k == "skills":
            return Multi(p["skills"][:15]) if p["skills"] else None
        return "__unknown__"

    # ---- 2. wording rules -------------------------------------------------------------
    # Rules answer only plain, unambiguous questions. A wrong auto-answer on a legal or personal
    # question is worse than asking, so anything compound, comparative or unusual returns None and
    # the user is asked once (the answer is then remembered in the answer bank).
    FOLLOW_UP = re.compile(r"^(if|when|where|please (provide|explain|describe|detail|list|specify)|provide|explain|describe)\b|"
                           r"\b(if (yes|no|so|not)|if the answer|provide details|please (explain|describe|specify)|"
                           r"which (locations|countries)|indicate all)\b")
    # conflict-of-interest / personal-history declarations: always the user's to answer
    CONFLICT = re.compile(r"relative|family|friend|spouse|partner|parent|sibling|child|referral|official|"
                          r"covered relationship|agreement|terminat|resign|criminal|convict|lawsuit")
    NOT_ABOUT_APPLICANT_ALONE = re.compile(
        r"relative|family|member|friend|spouse|partner|parent|sibling|child|anyone|someone|do you know|"
        r"government|military|official|agreement|terminat|resign|outside|third.party|agency|contractor|"
        r"referral|interview|covered relationship")

    def _company_words(self) -> list[str]:
        return [re.sub(r"[^a-z0-9]", "", w.lower()) for w in self.company_hints if w and len(w) > 2]

    def by_rules(self, f: FieldInfo):
        q = self.p["questions"]
        vol = self.p["voluntary"]
        links = self.p["links"]
        label = norm_question(f.label)
        choice = f.widget in ("dropdown", "radio", "multiselect")

        def pick(v, declined=False):
            if choice:
                if isinstance(v, bool):
                    return yesno(v)
                return [v] if v else (DECLINE if declined else None)
            if isinstance(v, bool):      # a yes/no fact is never a sensible answer to a free-text box
                return None
            return str(v) if v not in (None, "") else None

        if self.FOLLOW_UP.search(label):          # "If yes, please explain ...": depends on the earlier answer
            return None
        if len(label) > 400:                      # long legal text mentions many topics; keywords prove nothing
            return None
        if len(label) <= 80:                      # standard self-identification fields are short;
            if re.search(r"gender|sex\b", label) and "orientation" not in label:   # long legal questions are not
                return pick(vol["gender"], True)
            if re.search(r"hispanic|latino", label):
                return pick(vol["hispanic_latino"], True)
            if re.search(r"ethnic|race\b|racial", label):
                return pick(vol["ethnicity"], True)
            if re.search(r"veteran|military", label):
                return pick(vol["veteran_status"], True)
            if re.search(r"disab", label):
                return pick(vol["disability_status"], True)
        if self.CONFLICT.search(label):
            return None
        if re.search(r"sponsor", label):
            return pick(q["requires_sponsorship"])
        if re.search(r"authori[sz]ed to work|legally (able|allowed|eligible|entitled|authori[sz]ed)|right to work|"
                     r"eligible to work|work authori[sz]ation", label) and not re.search(
                         r"permanent|indefinite|unrestricted|citizen|resident|passport|document|evidence|proof", label):
            return pick(q["work_authorized"])
        if re.search(r"relocat", label) and not re.search(r"if not|able to work|currently (live|reside)", label):
            return pick(q["willing_to_relocate"])
        if re.search(r"(at least |over )?(18|eighteen) (years|or older)|legal age|age of (18|majority)|minimum (legal )?age", label):
            younger = re.search(r"younger|under|less than|below|minor", label)
            ov = q["over_18"]
            return pick((not ov) if (younger and isinstance(ov, bool)) else ov)
        if re.search(r"notice period", label):
            return pick(q["notice_period"])
        if re.search(r"expect\w*|desired|target", label) and re.search(r"salary|compensation|ctc|\bpay\b", label):
            return pick(q["expected_salary"])
        if re.search(r"(current|present).*(salary|compensation|ctc)", label):
            return pick(q["current_salary"])
        if (re.search(r"years of (relevant |total |professional |overall )*(work )?experience|how many years", label)
                and re.search(r"relevant|total|overall|professional|work experience|this (position|role|job)", label)
                and not re.search(r"using|designing|implementing|developing|\bwith\b|in the field|lifecycle|\bin [a-z]", label.replace("in this", ""))):
            return pick(q["years_experience"])
        if re.search(r"preferred (first )?name", label):
            return self.p["personal"]["preferred_name"] or self.p["personal"]["first_name"] or None
        if "linkedin" in label:
            return links["linkedin"] or None
        if "github" in label:
            return links["github"] or None
        if re.search(r"portfolio|personal (web)?site|website", label):
            return (links["portfolio"] or links["other"]) or None
        # "Have you ever worked for <this company>?" -- only when it is plainly about the applicant and
        # this employer, and only the safe answer: someone who never worked here is also not a current
        # or former employee. If the user HAS worked there, ask (current vs former is not knowable here).
        if (choice and self.p["application"]["previously_worked"] is False and len(label) <= 80
                and re.match(r"(have|did|were|are|do) you\b", label)
                and re.search(r"\b(ever|previously|formerly|currently)\b.{0,25}\b(worked|employed|employee|work)\b", label)
                and not self.NOT_ABOUT_APPLICANT_ALONE.search(label)
                and any(w and w in re.sub(r"[^a-z0-9]", "", label) for w in self._company_words())):
            return NO
        return None

    # ---- 3. answer bank ---------------------------------------------------------------
    def from_bank(self, f: FieldInfo):
        nq = norm_question(f.label)
        if not nq:
            return None
        best, score = None, 0.0
        for row in self.bank:
            r = difflib.SequenceMatcher(None, nq, row["norm_question"]).ratio()
            if r > score:
                best, score = row, r
        if best and score >= 0.86:
            return [best["answer"]] if f.widget in ("dropdown", "radio", "multiselect") else best["answer"]
        return None

    def __call__(self, f: FieldInfo):
        if f.widget == "file":
            return self.resume_path
        v = self.by_key(f)
        if v != "__unknown__":
            return v
        for source in (self.by_rules, self.from_bank):
            v = source(f)
            if v not in (None, "", []):
                return v
        return None
