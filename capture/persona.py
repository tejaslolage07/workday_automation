"""Fake test persona + resolver for the capture runs. Nothing here is the user's real data."""
from __future__ import annotations

from workday.forms import ANY, FieldInfo, Multi

PERSONA = {
    "legalName--firstName": "Test",
    "legalName--middleName": None,
    "legalName--lastName": "Candidate",
    "addressLine1": "221B Test Street",
    "addressLine2": "Test Layout",
    "addressLine3": "Test Area",
    "city": "Bengaluru",
    "postalCode": "560001",
    "phoneNumber": "9000000001",
}

# option preference lists (first one present wins)
# repeatable-section values (work experience / education / languages); first entry only
SECTION = {
    "jobTitle": "Software Engineer", "companyName": "Test Company", "location": "Bengaluru",
    "startDate": "2022-01", "endDate": "2024-06", "roleDescription": "Built backend services (test data).",
    "schoolName": "Test Institute of Technology", "school": ["Test Institute of Technology", "Institute of Technology"],
    "skills": Multi(["Python", "SQL"]), "degree": ["Bachelor", "B.Tech", "Bachelor's", "__any__"],
    "fieldOfStudy": ["Computer Science"], "firstYearAttended": "2014", "lastYearAttended": "2018",
    "language": ["English"],
}

PREFERRED = {
    "source": ["LinkedIn", "Job Board", "Job Site", "Internet", "Company Website", "Website", "Other"],
    "candidateIsPreviousWorker": ["No"],
    "country": ["India"],
    "countryRegion": ["Karnataka"],
    "phoneType": ["Mobile", "Cell", "Cellular", "Home Cellular"],
    "countryPhoneCode": ["India (+91)", "India"],
}


def resolver(email: str | None = None, defaults_for_unknown: bool = True, resume_path: str | None = None):
    """Value for a field, or None. In capture mode unknown *required* fields get a
    harmless default purely so the wizard can advance (nothing is ever submitted)."""

    from .mailbox import test_address  # Workday rejects reserved domains; use the real TEST mailbox
    email = email or test_address()

    def resolve(f: FieldInfo):
        if f.widget == "file":
            return resume_path
        if f.key == "emailAddress":
            return email
        if f.key in PERSONA:
            return PERSONA[f.key]
        if f.key in SECTION:
            return SECTION[f.key]
        if f.key in PREFERRED:
            return PREFERRED[f.key]
        if f.key in ("preferredCheck",) or "Local" in f.key:   # key, not label: "State/Local government" is a real question
            return None
        if not (f.required and defaults_for_unknown):
            return None
        if f.widget in ("text", "textarea"):
            return "Test"
        if f.widget == "radio":
            return ["No", "None", *(f.radios or [])[-1:]]
        if f.widget == "checkbox":
            return True
        if f.widget == "date":
            return "2027-01-15"   # e.g. 'when can you start'; capture never submits
        if f.widget in ("dropdown", "multiselect"):
            return [ANY]
        return None

    return resolve
