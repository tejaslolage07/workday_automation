"""Offline checks of ProfileResolver (profile -> field value). No browser, no network.

    .venv/bin/python tests/test_resolver.py
"""
import copy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.profile_schema import new_profile  # noqa: E402
from automation.resolver import DECLINE, ProfileResolver  # noqa: E402
from workday.forms import FieldInfo, Multi  # noqa: E402


def field(key="x", label="", widget="dropdown", occ=0, required=True):
    return FieldInfo(fid=f"formField-{key}", key=key, occ=occ, label=label, widget=widget, required=required, value="")


def resolver(profile, bank=None):
    return ProfileResolver(profile, "/tmp/resume.pdf", bank or [])


P = new_profile("test.user@example.invalid")
P["personal"].update(first_name="Test", last_name="Candidate")
P["education"] = [{"school": "Test Institute", "degree": "B.S.", "field_of_study": "Computer Science", "gpa": "",
                   "start_year": "2014", "end_year": "2018"}]
P["skills"] = ["Python", "SQL"]


def test_legal_questions_are_never_pre_answered():
    r = resolver(P)
    for label in ("Are you legally authorized to work in this country?", "Will you now or in the future require sponsorship?",
                  "Are you at least 18 years of age?", "Are you willing to relocate?"):
        assert r(field("a" * 32, label)) is None, label      # unanswered -> the run asks the user


def test_answered_legal_questions_are_used():
    q = copy.deepcopy(P)
    q["questions"].update(work_authorized=True, requires_sponsorship=False, over_18=True)
    r = resolver(q)
    assert r(field("a" * 32, "Are you legally authorized to work in India?")) == ["Yes"]
    assert r(field("a" * 32, "Will you require visa sponsorship?")) == ["No"]
    assert r(field("a" * 32, "7. Are you legally entitled to work in India for which you are applying?")) == ["Yes"]
    assert r(field("a" * 32, "Are you 18 years or older?")) == ["Yes"]


def test_voluntary_questions_decline_by_default():
    r = resolver(P)
    assert r(field("gender", "Gender")) == DECLINE
    assert r(field("a" * 32, "Veteran Status")) == DECLINE


def test_education_mapping_across_tenants():
    r = resolver(P)
    assert r(field("schoolName", "School or University", "text")) == "Test Institute"
    assert r(field("school", "School or University", "multiselect")) == "Test Institute"
    degree = r(field("degree", "Degree"))
    assert degree[0] == "B.S." and "BSc" in degree and "B.Eng" in degree, degree
    assert r(field("skills", "Skills", "multiselect")) == Multi(["Python", "SQL"])


def _answered_profile():
    q = copy.deepcopy(P)
    q["questions"].update(work_authorized=True, requires_sponsorship=False, willing_to_relocate=False, over_18=True,
                          notice_period="30 days", expected_salary="EXP", current_salary="CUR", years_experience="2")
    return q


HINTS = ["jll", "kla", "citi", "mastercard", "broadcom", "motorola"]


def test_rules_do_not_overreach_on_legal_or_personal_questions():
    """Each of these was auto-answered wrongly in an audit of 182 real questions. They must be asked instead."""
    r = ProfileResolver(_answered_profile(), "/tmp/r.pdf", [], company_hints=HINTS)
    asked = [
        ("dropdown", "Have you ever been terminated or asked to resign by any former employer for the following reasons:"),
        ("dropdown", "Do you have any relatives (1) or persons in any other Covered Relationships (2) currently working for Citi (3)"),
        ("dropdown", "Have you previously interviewed for employment with Broadcom or any of the Broadcom Inc. companies?"),
        ("dropdown", "Are you currently engaged in any outside employment or activity that you would like to continue if you are hired by Mastercard?"),
        ("dropdown", "Are you currently subject to any type of agreement, such as a non-competition or non-solicitation, with another employer"),
        ("dropdown", "Have your immediate family member(s) (spouse, parent, sibling or child) ever been employed by Mastercard?"),
        ("textarea", "If the answer to the above question is Yes, please provide details regarding your expected future work authorization"),
        ("textarea", "For those locations or countries in which you are seeking employment, indicate all locations or countries for which you require sponsorship"),
        ("dropdown", "Are you able to work on a daily basis in the work location listed for this position? If not, are you willing to relocate"),
        ("dropdown", "Do you have the permanent/indefinite unrestricted right to work in the country to which you're applying?"),
        ("dropdown", "7. Are you legally entitled to work in India for which you are applying and can provide evidence?"),
        ("dropdown", "How many years of experience do you have designing solutions using Machine Learning (ML), Generative Artificial Intelligence"),
        ("dropdown", "2) Have you ever been employed by or served (full-time or part-time) in any of the following positions? U.S. military or government"),
        ("dropdown", "To the best of your knowledge, are you a referral or relative of a current Senior Government Official (SGO)(1) "
                     "and/or do you currently hold a SGO position? " + "(1) SGO is an official who makes decisions on behalf of a "
                     "government entity in relation to business with Citi and may be a sponsor of transactions. " * 6),
        ("dropdown", "Have you ever been employed by Broadcom, or any of the Broadcom Inc. companies (Eg: VMware, Avago, LSI, CA, Symantec)?"),
        ("dropdown", "State Street has a policy of zero tolerance of corruption in any form and, as an equal opportunity employer, ensures that no veteran"),
    ]
    for widget, label in asked:
        assert r(field("a" * 32, label, widget)) is None, label


def test_rules_still_answer_the_plain_questions_correctly():
    r = ProfileResolver(_answered_profile(), "/tmp/r.pdf", [], company_hints=HINTS)
    f = lambda label, w="dropdown": r(field("a" * 32, label, w))
    assert f("Are you younger than 18 years old?") == ["No"]          # the opposite question gets the opposite answer
    assert f("Are you 18 years or older?") == ["Yes"]
    assert f("Do you now or in the future require sponsorship for an employment visa?") == ["No"]
    assert f("Current Salary Expectations:", "textarea") == "EXP"        # 'expectations' beats 'current'
    assert f("Current Base/Gross Salary:", "text") == "CUR"
    assert f("What is your expected CTC?", "text") == "EXP"
    assert f("How many years of relevant work experience related to this position do you have?", "text") == "2"
    assert f("Have you ever worked for Mastercard?") == ["No"]          # plainly about the applicant and this employer
    assert f("Are you willing to relocate?") == ["No"]


def test_worked_here_rule_stays_quiet_when_the_answer_is_not_a_plain_no():
    q = _answered_profile()
    q["application"]["previously_worked"] = True
    r = ProfileResolver(q, "/tmp/r.pdf", [], company_hints=HINTS)
    assert r(field("a" * 32, "Have you ever worked for Mastercard?")) is None   # current vs former is not knowable
    r2 = ProfileResolver(_answered_profile(), "/tmp/r.pdf", [], company_hints=["otherco"])
    assert r2(field("a" * 32, "Have you ever worked for Mastercard?")) is None  # not this company


def test_phone_type_matches_tenant_specific_wording():
    wanted = resolver(P)(field("phoneType", "Phone Device Type"))
    assert wanted[0] == "Mobile" and "Cellular" in wanted and "Home Cellular" in wanted, wanted   # NVIDIA offers only Home / Home Cellular


def test_second_entry_is_absent_not_invented():
    r = resolver(P)
    assert r(field("schoolName", "School", "text", occ=1)) is None


def test_answer_bank_is_reused_for_the_same_question():
    bank = [{"question": "Are you a current employee?", "norm_question": "are you a current employee", "answer": "No"}]
    r = resolver(P, bank)
    assert r(field("b" * 32, "Are you a current employee?")) == ["No"]
    assert r(field("b" * 32, "Completely different question about pets")) is None


def _three_schools():
    q = copy.deepcopy(P)
    q["education"] = [{"school": s, "degree": "B.Tech", "field_of_study": f, "gpa": "", "start_year": "2010", "end_year": "2014"}
                      for s, f in (("School A", "Physics"), ("School B", "Maths"), ("School C", "Chemistry"))]
    return q


def test_skipping_an_entry_moves_later_entries_up():
    """Workday numbers entries by position. When the entry for profile item 0 is removed, the entry now at
    position 0 is profile item 1: filling it from item 0 again would enter the wrong school's data."""
    r = resolver(_three_schools())
    school = lambda occ: r(field("school", "School or University", "multiselect", occ=occ))
    major = lambda occ: r(field("fieldOfStudy", "Field of Study", "dropdown", occ=occ))
    assert [school(0), school(1), school(2), school(3)] == ["School A", "School B", "School C", None]
    r.skip_entry("Education", 0)                       # entry 0 (School A) was removed from the form
    assert [school(0), school(1), school(2)] == ["School B", "School C", None]
    assert major(0) == ["Maths"] and major(1) == ["Chemistry"]      # every field of an entry follows its school
    r.skip_entry("Education", 1)                       # Workday now shows B, C; the user skips position 1 (School C)
    assert [school(0), school(1)] == ["School B", None]
    assert r(field("jobTitle", "Job Title", "text", occ=0)) is None   # other sections are untouched


def test_skipping_one_section_does_not_touch_another():
    q = _three_schools()
    q["work_experience"] = [{"title": "First", "company": "X", "location": "", "start": "2020-01", "end": "2021-01", "current": False, "description": ""},
                            {"title": "Second", "company": "Y", "location": "", "start": "2021-02", "end": "2022-01", "current": False, "description": ""}]
    r = resolver(q)
    r.skip_entry("Education", 0)
    assert r(field("jobTitle", "Job Title", "text", occ=0)) == "First" and r(field("jobTitle", "Job Title", "text", occ=1)) == "Second"
    r.skip_entry("Work Experience", 0)
    assert r(field("jobTitle", "Job Title", "text", occ=0)) == "Second"


def test_which_fields_belong_to_a_removable_entry():
    from workday.sections import section_of
    assert section_of("school") == "Education" and section_of("schoolName") == "Education" and section_of("degree") == "Education"
    assert section_of("jobTitle") == "Work Experience" and section_of("language") == "Languages"
    for plain in ("legalName--firstName", "phoneNumber", "source", "skills", "a" * 32):   # never offered a skip
        assert section_of(plain) is None, plain


def test_resume_goes_to_file_widgets():
    assert resolver(P)(field("", "Upload a file", "file")) == "/tmp/resume.pdf"


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print("ok  ", t.__name__)
    print(f"{len(tests)} resolver tests passed")
