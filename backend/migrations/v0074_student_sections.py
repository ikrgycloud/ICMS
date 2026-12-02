"""Add explicit student cohorts without changing existing subject classes."""
from sqlalchemy import inspect, text

VERSION = "0074_student_sections"


def upgrade(engine):
    from domain_models import StudentSection, StudentSectionMember
    StudentSection.__table__.create(engine, checkfirst=True)
    StudentSectionMember.__table__.create(engine, checkfirst=True)
    columns = {column["name"] for column in inspect(engine).get_columns("sections")}
    with engine.begin() as connection:
        if "student_section_id" not in columns:
            connection.execute(text("ALTER TABLE sections ADD COLUMN student_section_id VARCHAR REFERENCES student_sections(id)"))
        connection.execute(text("CREATE INDEX IF NOT EXISTS ix_sections_student_section_id ON sections(student_section_id)"))
