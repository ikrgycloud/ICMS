"""Campus buildings and numbered department rooms."""
VERSION = '0076_campus_facilities'


def upgrade(engine):
    from domain_models import CampusBuilding, CampusBuildingRoom
    CampusBuilding.__table__.create(engine, checkfirst=True)
    CampusBuildingRoom.__table__.create(engine, checkfirst=True)
