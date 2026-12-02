VERSION = "0073_faculty_registration"


def upgrade(engine):
    from domain_models import FacultyRegistration, FacultyDocument
    FacultyRegistration.__table__.create(engine, checkfirst=True)
    FacultyDocument.__table__.create(engine, checkfirst=True)
