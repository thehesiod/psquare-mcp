from __future__ import annotations

import asyncio
import json
import os

from bs4 import BeautifulSoup

from parentsquare_mcp import audit
from parentsquare_mcp.parsers import admin


# --- roster parsing ----------------------------------------------------------

def test_parse_roster_students_maps_positional_columns():
    rows = [
        [None, 56186074, None, "2nd Grade", "SIS-1", "STATE-9", "Doe, Jane", "Alex Doe, Sam Roe",
         "", "", "Active", 4, "No", None],
        [None, None, None, None, None, None, None, None, "", "", None, None, "No", None],  # skipped
    ]
    students = admin.parse_roster_students(rows)
    assert len(students) == 1
    s = students[0]
    assert s.id == 56186074
    assert s.name == "Doe, Jane"
    assert s.grade == "2nd Grade"
    assert s.student_sis_id == "SIS-1"
    assert s.parents == "Alex Doe, Sam Roe"
    assert s.grade_position == 4
    assert s.state_id == "STATE-9"
    assert s.account_status == "Active"


def test_parse_roster_parents_maps_positional_columns():
    rows = [
        [None, 20000008, "Parent, Alex", "Jane Doe (2nd Grade)", "a@example.com",
         "123-555-0100", "123-555-0199", "Jul 7, 2026", "Yes", "No", 1, None],
    ]
    parents = admin.parse_roster_parents(rows)
    assert len(parents) == 1
    p = parents[0]
    assert p.user_id == 20000008
    assert p.name == "Parent, Alex"
    assert p.students == "Jane Doe (2nd Grade)"
    assert p.email == "a@example.com"
    assert p.phone == "123-555-0100"
    assert p.registered is True
    assert p.secondary_phone == "123-555-0199"


def test_parse_grades_from_select():
    html = """
    <select name="student[grade_id]">
      <option value="">Select Grade</option>
      <option value="545988">Test Grade (admin use only)</option>
      <option value="100870">Kindergarten</option>
    </select>
    """
    grades = admin.parse_grades(BeautifulSoup(html, "html.parser"))
    assert [(g.id, g.name) for g in grades] == [
        (545988, "Test Grade (admin use only)"),
        (100870, "Kindergarten"),
    ]


# --- edit-form extraction (value attr precedes name, JS-escaped) -------------

STUDENT_EDIT_JS = (
    r'x(".. <input class=\"form-control\" type=\"text\" value=\"Jane\" '
    r'name=\"student[first_name]\" id=\"student_first_name\" \/>'
    r'<input type=\"text\" value=\"Doe\" name=\"student[last_name]\" \/>'
    r'<input type=\"text\" name=\"student[external_id]\" \/>'
    r'<input value=\"545988\" type=\"hidden\" name=\"student[grade_id]\" \/> ..")'
)


def test_extract_student_edit_fields():
    f = admin.extract_student_edit_fields(STUDENT_EDIT_JS)
    assert f["first_name"] == "Jane"
    assert f["last_name"] == "Doe"
    assert f["external_id"] == ""
    assert f["grade_id"] == "545988"


def test_extract_student_edit_fields_never_reports_sections():
    """The edit form never marks a section <option> selected, so any scraped
    value would be a false empty list that wipes the student's classes."""
    js = STUDENT_EDIT_JS.replace(
        r"..\")",
        r'<select name=\"student[section_ids][]\" data-initval=\"[]\">'
        r"<option value=\"\">Select Class</option>"
        r'<option value=\"20000009\">Mr. Smith Class</option></select> ..")',
    )
    assert "section_ids" not in admin.extract_student_edit_fields(js)


PARENT_EDIT_JS = (
    r'<input type=\"text\" value=\"Alex\" name=\"user[first_name]\" \/>'
    r'<input type=\"text\" value=\"Parent\" name=\"user[last_name]\" \/>'
    r'<input type=\"hidden\" value=\"20000007\" name=\"user[contacts_attributes][0][id]\" \/>'
    r'<input type=\"hidden\" value=\"20000007\" name=\"user[contacts_attributes][2][id]\" \/>'
)


def test_extract_parent_edit_fields():
    f = admin.extract_parent_edit_fields(PARENT_EDIT_JS)
    assert f["first_name"] == "Alex"
    assert f["last_name"] == "Parent"
    assert f["contact_id"] == "20000007"


# --- GraphQL profile ---------------------------------------------------------

def test_parse_student_profile():
    data = {
        "studentProfileView": {
            "studentId": 56186074,
            "fullName": "Jane Doe",
            "firstName": "Jane",
            "lastName": "Doe",
            "schoolId": 10001,
            "schoolName": "Test School",
            "gradeName": "2nd Grade",
            "externalId": "SIS-1",
            "parents": [{"fullName": "Alex Doe", "profilePath": "/x"}],
            "sections": [{"name": "Class", "period": "1", "room": "A",
                          "teachers": [{"fullName": "Ms. T"}]}],
        }
    }
    p = admin.parse_student_profile(data)
    assert p.student_id == 56186074
    assert p.student_sis_id == "SIS-1"
    assert p.parents == [{"name": "Alex Doe", "profile_path": "/x"}]
    assert p.sections[0]["teachers"] == ["Ms. T"]


def test_parse_student_profile_none():
    assert admin.parse_student_profile({"studentProfileView": None}) is None


# --- body builders -----------------------------------------------------------

def test_build_add_student_body():
    b = admin.build_add_student_body("Jane", "Doe", 545988, "SIS-1")
    assert b["student[first_name]"] == "Jane"
    assert b["student[grade_id]"] == "545988"
    assert b["student[external_id]"] == "SIS-1"
    assert b["commit"] == "Add Student"
    assert "student[section_ids][]" not in b


def test_build_edit_student_body_uses_patch():
    b = admin.build_edit_student_body("Jane", "Doe", "545988", "SIS-9")
    assert b["_method"] == "patch"
    assert b["student[external_id]"] == "SIS-9"
    assert b["commit"] == "Save"


def test_build_edit_student_body_omits_sections_by_default():
    """Regression: sending student[section_ids][] is a full replace, so an edit
    that isn't changing enrollment must omit the key or it wipes every class."""
    b = admin.build_edit_student_body("Jane", "Doe", "545988", "SIS-9")
    assert "student[section_ids][]" not in b


def test_build_edit_student_body_replaces_sections_when_given():
    b = admin.build_edit_student_body("Jane", "Doe", "545988", section_ids=["1", "2"])
    assert b["student[section_ids][]"] == ["1", "2"]


def test_build_edit_student_body_explicit_empty_list_clears():
    b = admin.build_edit_student_body("Jane", "Doe", "545988", section_ids=[])
    assert b["student[section_ids][]"] == ""


def test_build_edit_parent_body_omits_kids_and_shares_contact_id():
    b = admin.build_edit_parent_body("Alex", "Parent", "20000007", email="new@x.com", phone="1")
    assert b["_method"] == "patch"
    assert b["user[contacts_attributes][0][email]"] == "new@x.com"
    assert b["user[contacts_attributes][0][id]"] == "20000007"
    assert b["user[contacts_attributes][2][phone]"] == "1"
    assert b["user[contacts_attributes][2][id]"] == "20000007"
    assert not any("kids_attributes" in k for k in b)


def test_build_edit_parent_body_only_email():
    b = admin.build_edit_parent_body("Alex", "Parent", "20000007", email="new@x.com")
    assert "user[contacts_attributes][0][email]" in b
    assert not any("[2][phone]" in k for k in b)


def test_build_link_guardian_body_adds_new_kid_only():
    b = admin.build_link_guardian_body(10001, 20000005, 545988)
    kid_keys = [k for k in b if "kids_attributes" in k]
    idx = {k.split("][")[0].split("[")[-1] for k in kid_keys}  # the numeric key
    assert len(idx) == 1
    assert any(v == "20000005" for v in b.values())
    assert b["_method"] == "patch"


# --- response interpretation -------------------------------------------------

def test_write_succeeded_true_on_reload_js():
    assert admin.write_succeeded(200, "text/javascript; charset=utf-8",
                                 "$('#page_loading').show(); window.location.reload(true);")


def test_write_succeeded_false_on_html_error():
    assert not admin.write_succeeded(404, "text/html; charset=utf-8", "<html>404</html>")


def test_write_succeeded_false_on_200_non_js():
    assert not admin.write_succeeded(200, "text/html", "<form>errors</form>")


# --- read-back verification predicates --------------------------------------

_GUARDIANS = [
    {"name": "Alex Doe", "profile_path": "/schools/10001/users/20000006"},
    {"name": "Sam  Roe", "profile_path": "/schools/10001/users/42"},
]


def test_guardian_present_matches_case_and_whitespace_insensitively():
    assert admin.guardian_present(_GUARDIANS, "sam", "roe")
    assert admin.guardian_present(_GUARDIANS, "Alex", "Doe")


def test_guardian_present_false_when_absent():
    assert not admin.guardian_present(_GUARDIANS, "Test", "Parent4")
    assert not admin.guardian_present([], "Test", "Parent4")


def test_guardian_linked_matches_user_id_in_profile_path():
    assert admin.guardian_linked(_GUARDIANS, 20000006)
    assert admin.guardian_linked(_GUARDIANS, "42")


def test_guardian_linked_false_when_user_id_absent():
    assert not admin.guardian_linked(_GUARDIANS, 99999)
    assert not admin.guardian_linked([], 42)


def test_roster_has_student_matches_last_comma_first():
    students = admin.parse_roster_students([
        [None, 56341978, None, "Test Grade (admin use only)", None, None,
         "Student4, Test", "", None, None, None, 0],
    ])
    assert admin.roster_has_student(students, "Test", "Student4")
    assert not admin.roster_has_student(students, "Test", "Student5")


# --- invitations -------------------------------------------------------------

# Real captured flash bodies (verified live 2026-07-09 against Test Grade records).
_SINGLE_INVITE_OK = (
    '$(".flash-message").replaceWith("\\n<div class=\\"flash-message\\">\\n'
    '<div role=\\"alert\\" class=\\"alert alert-dismissable alert-success\\">\\n'
    '<span id=\\"flash_notice\\">Successfully sent invitation email to user.<\\/span>\\n'
    '<\\/div>\\n<\\/div>");'
)
_BULK_INVITE_OK = (
    '$(".flash-message").replaceWith("\\n<div class=\\"flash-message\\">\\n'
    '<div role=\\"alert\\" class=\\"alert alert-dismissable alert-success\\">\\n'
    '<span id=\\"flash_notice\\">Successfully sent email/text to 2 unregistered '
    'out of 2 selected users<\\/span>\\n<\\/div>\\n<\\/div>");'
)
_INVITE_FAIL = (
    '$(".flash-message").replaceWith("\\n<div class=\\"flash-message\\">\\n'
    '<div role=\\"alert\\" class=\\"alert alert-dismissable alert-danger\\">\\n'
    '<span id=\\"flash_alert\\">Something went wrong.<\\/span>\\n<\\/div>\\n<\\/div>");'
)
_STAFF_VALIDATION_FAIL = (
    '$("#modal-add-user-error").html("\\n<div class=\\"flash-message\\">\\n'
    '<div role=\\"alert\\" class=\\"alert alert-dismissable alert-danger\\">\\n'
    '<span id=\\"flash_alert\\">Email is required for staff users.<\\/span>\\n'
    '<button class=\\"close\\">×<\\/button>\\n'
    '<\\/div>\\n<\\/div>\\n");'
)


def test_write_succeeded_true_on_success_flash():
    assert admin.write_succeeded(200, "text/javascript; charset=utf-8", _SINGLE_INVITE_OK)
    assert admin.write_succeeded(200, "text/javascript; charset=utf-8", _BULK_INVITE_OK)


def test_write_succeeded_false_on_danger_flash_even_with_reload():
    # A generic reload/loading script alongside an error flash must not read as success.
    body = _INVITE_FAIL + " $('#page_loading').show();"
    assert not admin.write_succeeded(200, "text/javascript; charset=utf-8", body)


def test_write_succeeded_false_on_staff_modal_validation_error():
    assert not admin.write_succeeded(
        200, "text/javascript; charset=utf-8", _STAFF_VALIDATION_FAIL
    )


def test_parse_flash_message_single_and_bulk():
    assert admin.parse_flash_message(_SINGLE_INVITE_OK) == "Successfully sent invitation email to user."
    assert (
        admin.parse_flash_message(_BULK_INVITE_OK)
        == "Successfully sent email/text to 2 unregistered out of 2 selected users"
    )
    assert admin.parse_flash_message(_INVITE_FAIL) == "Something went wrong."
    assert admin.parse_flash_message(_STAFF_VALIDATION_FAIL) == "Email is required for staff users."
    assert admin.parse_flash_message("$('#page_loading').show();") is None


def test_build_bulk_invite_body():
    b = admin.build_bulk_invite_body([71672653, 20000006])
    assert b == {"ids": "71672653,20000006", "role": "PARENT", "selected": 2}


# --- write gate + audit ------------------------------------------------------

def test_writes_enabled_default_off(monkeypatch):
    monkeypatch.delenv("PS_ENABLE_WRITES", raising=False)
    assert audit.writes_enabled() is False
    monkeypatch.setenv("PS_ENABLE_WRITES", "1")
    assert audit.writes_enabled() is True
    monkeypatch.setenv("PS_ENABLE_WRITES", "no")
    assert audit.writes_enabled() is False


def test_audit_write_appends_jsonl(tmp_path, monkeypatch):
    log = tmp_path / "audit.log"
    monkeypatch.setenv("PS_AUDIT_LOG", str(log))
    audit.audit_write("add_student", {"first_name": "Jane"}, True, "HTTP 200")
    audit.audit_write("edit_student", {"student_id": 1}, False, "blocked")
    lines = log.read_text().strip().splitlines()
    assert len(lines) == 2
    rec = json.loads(lines[0])
    assert rec["tool"] == "add_student"
    assert rec["ok"] is True
    assert rec["args"] == {"first_name": "Jane"}
    assert "timestamp" in rec


# --- write-gate decorator ----------------------------------------------------

def test_write_gated_blocks_and_audits_when_disabled(tmp_path, monkeypatch):
    from parentsquare_mcp.audit import WRITES_DISABLED_MESSAGE
    from parentsquare_mcp.server import _write_gated

    log = tmp_path / "audit.log"
    monkeypatch.setenv("PS_AUDIT_LOG", str(log))
    monkeypatch.delenv("PS_ENABLE_WRITES", raising=False)

    calls: list[tuple] = []

    @_write_gated
    async def add_student(school_id: int, first_name: str, context=None):
        calls.append((school_id, first_name))
        return "ran"

    result = asyncio.run(add_student(10001, "Jane", context="CTX"))
    assert result == WRITES_DISABLED_MESSAGE
    assert calls == []  # tool body never invoked
    rec = json.loads(log.read_text().strip())
    assert rec["tool"] == "add_student"
    assert rec["ok"] is False
    assert rec["args"] == {"school_id": 10001, "first_name": "Jane"}  # context excluded
    assert "blocked" in rec["detail"]


def test_write_gated_runs_when_enabled(monkeypatch):
    from parentsquare_mcp.server import _write_gated

    monkeypatch.setenv("PS_ENABLE_WRITES", "1")
    calls: list[tuple] = []

    @_write_gated
    async def add_student(school_id: int, first_name: str, context=None):
        calls.append((school_id, first_name))
        return "ran"

    assert asyncio.run(add_student(10001, "Jane", context="CTX")) == "ran"
    assert calls == [(10001, "Jane")]


def test_write_gated_preserves_signature():
    import inspect

    from parentsquare_mcp.server import _write_gated

    async def add_student(school_id: int, first_name: str, context=None):
        return "ran"

    wrapped = _write_gated(add_student)
    assert list(inspect.signature(wrapped).parameters) == ["school_id", "first_name", "context"]


# --- read-back-aware write result formatting ---------------------------------

class _FakeResp:
    def __init__(self, status_code=200, content_type="text/javascript", text="window.location.reload(true);"):
        self.status_code = status_code
        self.headers = {"content-type": content_type}
        self.text = text


def test_write_result_verified_reports_verified(tmp_path, monkeypatch):
    from parentsquare_mcp.server import _write_result_verified

    monkeypatch.setenv("PS_AUDIT_LOG", str(tmp_path / "audit.log"))
    msg = _write_result_verified("add_parent", {}, _FakeResp(), True)
    assert "verified" in msg.lower() and msg.startswith("✅")


def test_write_result_verified_warns_when_not_found(tmp_path, monkeypatch):
    from parentsquare_mcp.server import _write_result_verified

    log = tmp_path / "audit.log"
    monkeypatch.setenv("PS_AUDIT_LOG", str(log))
    msg = _write_result_verified("add_parent", {}, _FakeResp(), False)
    assert msg.startswith("⚠️") and "did NOT persist" in msg
    assert json.loads(log.read_text().strip())["ok"] is False  # 200 body, still audited as failure


def test_write_result_verified_unverified_when_readback_unavailable(tmp_path, monkeypatch):
    from parentsquare_mcp.server import _write_result_verified

    monkeypatch.setenv("PS_AUDIT_LOG", str(tmp_path / "audit.log"))
    msg = _write_result_verified("add_parent", {}, _FakeResp(), None)
    assert msg.startswith("✅") and "could not run" in msg


def test_write_result_verified_http_failure_short_circuits(tmp_path, monkeypatch):
    from parentsquare_mcp.server import _write_result_verified

    monkeypatch.setenv("PS_AUDIT_LOG", str(tmp_path / "audit.log"))
    resp = _FakeResp(status_code=404, content_type="text/html", text="<html>nope</html>")
    msg = _write_result_verified("add_parent", {}, resp, True)  # verified ignored on HTTP failure
    assert msg.startswith("❌") and "404" in msg
