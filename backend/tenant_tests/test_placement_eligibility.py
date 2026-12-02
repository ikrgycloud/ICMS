"""Placement visibility is evaluated in the selected institute database."""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from isolated_test_environment import prepare
prepare()

import os
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "sqlite://")
os.environ.setdefault("JWT_SECRET", "placement-test-secret")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from database import Base
import domain_models as D
from domain_api import PlacementDriveCreate, create_placement_drive, placements
from tenancy_context import database_id


class PlacementEligibilityTests(unittest.TestCase):
    def test_institute_creation_and_cgpa_filter(self):
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        token = database_id.set("institute-a")
        try:
            with Session(engine, expire_on_commit=False) as s:
                s.add_all([
                    D.Student(id="eligible", tenant_id="a", user_id="u1", cgpa=8.0),
                    D.Student(id="ineligible", tenant_id="a", user_id="u2", cgpa=6.0),
                    D.Student(id="other", tenant_id="b", user_id="u3", cgpa=9.0),
                ])
                s.commit()
                admin = {"sub": "admin", "tenant_id": "a", "office_n": 28, "role": "Super Admin"}
                with patch("domain_api.write_audit", side_effect=lambda session, *args: session.commit()):
                    create_placement_drive(PlacementDriveCreate(company="Example", role="Engineer", ctc=5,
                        date=date.today() + timedelta(days=5), eligible_cgpa=7), admin, s)
                for user, tenant, expected in [("u1", "a", 1), ("u2", "a", 0), ("u3", "b", 0)]:
                    result = placements({"sub": user, "tenant_id": tenant, "office_n": 36}, s)
                    self.assertEqual(len(result["drives"]), expected)
        finally:
            database_id.reset(token)
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
