"""Control-plane tables. These exist only in the original management database."""
from datetime import datetime
from sqlalchemy import Column, String, Integer, DateTime, ForeignKey, UniqueConstraint
from sqlalchemy.orm import declarative_base

RegistryBase = declarative_base()


class CampusGroup(RegistryBase):
    """Control-plane campus grouping; college operational DBs stay separate."""
    __tablename__ = 'campus_groups'
    __table_args__ = (UniqueConstraint('owner_tenant_id', 'code', name='uq_campus_group_owner_code'),)
    id = Column(String, primary_key=True)
    owner_tenant_id = Column(String, nullable=False, index=True)
    code = Column(String(40), nullable=False)
    name = Column(String(200), nullable=False)
    location = Column(String(200), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class CampusCollege(RegistryBase):
    __tablename__ = 'campus_colleges'
    institute_id = Column(String, ForeignKey('managed_institutes.id'), primary_key=True)
    campus_id = Column(String, ForeignKey('campus_groups.id'), nullable=False, index=True)


class CampusLeadership(RegistryBase):
    """Explicit logical identity reference; no cross-database foreign keys."""
    __tablename__ = 'campus_leadership'
    campus_id = Column(String, ForeignKey('campus_groups.id'), primary_key=True)
    identity_institute_id = Column(String, ForeignKey('managed_institutes.id'), primary_key=True)
    user_id = Column(String, primary_key=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class Institute(RegistryBase):
    __tablename__ = "managed_institutes"
    id = Column(String, primary_key=True)
    code = Column(String(40), unique=True, nullable=False)
    name = Column(String(200), nullable=False)
    location = Column(String(200), nullable=False)
    address = Column(String(500), default="")
    email = Column(String(200), default="")
    phone = Column(String(40), default="")
    owner_tenant_id = Column(String, nullable=False, index=True)
    database_name = Column(String, nullable=False, unique=True)
    status = Column(String, nullable=False, default="provisioning")
    employee_sequence = Column(Integer, nullable=False, default=0)
    created_by = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    provisioning_started_at = Column(DateTime, default=datetime.utcnow)


class EmployeeDirectory(RegistryBase):
    """Login routing only: passwords and staff profiles remain in institute DBs."""
    __tablename__ = "institute_employee_directory"
    employee_id = Column(String, primary_key=True)
    institute_id = Column(String, nullable=False, index=True)
    user_id = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
