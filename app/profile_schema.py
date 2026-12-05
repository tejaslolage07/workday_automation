"""The user's standardised Workday answers. Keys mirror what Workday asks, grouped the way the
profile page presents them. Everything is optional except where Workday itself requires it."""
from __future__ import annotations

import copy

DEFAULT_PROFILE: dict = {
    "personal": {"prefix": "", "first_name": "", "middle_name": "", "last_name": "", "preferred_name": ""},
    "contact": {"email": "", "phone_type": "Mobile", "phone_country_code": "India (+91)",
                "phone_number": "", "phone_extension": ""},
    "address": {"country": "India", "line1": "", "line2": "", "line3": "", "city": "", "state": "", "postal_code": ""},
    "application": {"how_did_you_hear": "LinkedIn", "previously_worked": False},
    # answers to the questions tenants ask most often in 'Application Questions'
    # None = not answered yet: the run pauses and asks. Never pre-answer legal statements for the user.
    "questions": {"work_authorized": None, "requires_sponsorship": None, "willing_to_relocate": None,
                  "over_18": None, "notice_period": "", "expected_salary": "", "current_salary": "",
                  "years_experience": ""},
    # 'Voluntary Disclosures' / 'Self Identify'. Blank = decline to answer.
    "voluntary": {"gender": "", "ethnicity": "", "hispanic_latino": "", "veteran_status": "", "disability_status": ""},
    "links": {"linkedin": "", "github": "", "portfolio": "", "other": ""},
    "work_experience": [],   # {title, company, location, start (YYYY-MM), end (YYYY-MM), current, description}
    "education": [],         # {school, degree, field_of_study, gpa, start_year, end_year}
    "skills": [],            # ["Python", ...]
    "languages": [],         # {language, proficiency}
    "certifications": [],    # {name, number, issued, expires}
}

DEFAULT_SETTINGS: dict = {
    "auto_submit": False,        # False = stop at Review and wait for the user's confirmation
    "imap_auto_verify": False,   # opt-in: read Workday verification mail from the user's inbox
    "imap_host": "imap.gmail.com",
    "imap_user": "",
    "imap_password_enc": "",     # encrypted; never returned to the browser
}


def merge(base: dict, incoming: dict) -> dict:
    """Overlay ``incoming`` on ``base``; only known sections/keys are accepted."""
    out = copy.deepcopy(base)
    for section, default in DEFAULT_PROFILE.items():
        if section not in incoming:
            continue
        val = incoming[section]
        if isinstance(default, dict) and isinstance(val, dict):
            for k in default:
                if k in val:
                    out[section][k] = val[k]
        elif isinstance(default, list) and isinstance(val, list):
            out[section] = val
    return out


def new_profile(email: str) -> dict:
    p = copy.deepcopy(DEFAULT_PROFILE)
    p["contact"]["email"] = email
    return p
