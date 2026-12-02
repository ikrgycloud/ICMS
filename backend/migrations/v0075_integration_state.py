"""Persist connector preferences separately in each institute database."""
VERSION = '0075_integration_state'


def upgrade(engine):
    from models import IntegrationState
    IntegrationState.__table__.create(engine, checkfirst=True)
