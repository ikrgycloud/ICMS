VERSION = "0072_outbound_email"


def upgrade(engine):
    from models import OutboundEmail
    OutboundEmail.__table__.create(engine, checkfirst=True)
