"""Regression coverage for the synthetic workflow-demo provisioner."""
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import provision_workflow_demo as demo


def test_demo_employee_only_attaches_faculty_registration_to_faculty_roles():
    """Non-faculty demo users must not generate faculty offer-letter records."""
    calls = []

    def create(institute_id, body, ctx, registration=None, documents=None):
        calls.append((body.office_n, registration, documents))
        return {"employee": {"employee_id": "QA-EMP00001"}}

    class FakeStaff:
        id = "staff-1"
        user_id = "user-1"

    class FakeQuery:
        def filter_by(self, **kwargs):
            return self

        def first(self):
            return None

        def one(self):
            return FakeStaff()

    class FakeSession:
        def query(self, *_):
            return FakeQuery()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    class FakeContext:
        def __enter__(self):
            return None

        def __exit__(self, *_):
            return False

    row = type("Institute", (), {"id": "qa-institute"})()
    ctx = {"sub": "superadmin"}
    with patch.object(demo, "_create_employee", side_effect=create), \
         patch.object(demo, "institute_context", return_value=FakeContext()), \
         patch.object(demo, "SessionLocal", return_value=FakeSession()), \
         patch.object(demo, "account_alias"):
        demo.employee(row, ctx, "demo-principal", "Demo Principal", 4)
        demo.employee(row, ctx, "demo-faculty", "Demo Faculty", 13, "demo_dept_CSE")

    assert calls[0][0] == 4
    assert calls[0][1] is None
    assert calls[0][2] == []
    assert calls[1][0] == 13
    assert calls[1][1]["bank_details_test_only"] is True
    assert calls[1][2] == []
