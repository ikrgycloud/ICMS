# -*- coding: utf-8 -*-
"""
Data model (Document §12). Identity is separated from designation:
  Person -> User -> UserRole -> Role -> RolePermission -> Permission
with OrgScope, Delegation and ApprovalLimit composing effective authority.
Every table carries tenant_id (Document §6 multi-tenancy).
"""
from datetime import datetime
from sqlalchemy import (Column, Integer, String, Boolean, Float, DateTime, Text,
                        ForeignKey, Index)
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()


class IntegrationState(Base):
    """Connector preferences belong to the selected physical institute DB."""
    __tablename__ = 'integration_states'
    tenant_id = Column(String, primary_key=True)
    key = Column(String, primary_key=True)
    enabled = Column(Boolean, nullable=False, default=False)
    health = Column(String, nullable=False, default='unconfigured')
    last_sync = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow)


class Tenant(Base):
    __tablename__ = "tenants"
    id = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class OrgScope(Base):
    """The scope tree (Document §11) — global→university→campus→…→individual."""
    __tablename__ = "org_scopes"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    level = Column(String)           # one of SCOPE_LEVELS
    name = Column(String)
    parent_id = Column(String, ForeignKey("org_scopes.id"), nullable=True)


class Person(Base):
    __tablename__ = "persons"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    name = Column(String)
    email = Column(String)
    contact = Column(String)


class Designation(Base):
    """A person's designation is NOT a permission (Document design rule)."""
    __tablename__ = "designations"
    id = Column(String, primary_key=True)
    person_id = Column(String, ForeignKey("persons.id"))
    title = Column(String)
    employee_id = Column(String)


class User(Base):
    __tablename__ = "users"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    person_id = Column(String, ForeignKey("persons.id"))
    username = Column(String, unique=True, index=True)
    password_hash = Column(String)
    status = Column(String, default="active")
    mfa_enabled = Column(Boolean, default=True)
    office_n = Column(Integer)          # primary office
    role = Column(String)               # primary role label (head role)
    scope_level = Column(String)        # resolved scope level
    scope_ref = Column(String, default="t_main")


class Role(Base):
    __tablename__ = "roles"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    office_n = Column(Integer)
    name = Column(String)
    category = Column(String)           # level name


class Permission(Base):
    __tablename__ = "permissions"
    id = Column(String, primary_key=True)
    resource = Column(String)
    action = Column(String)             # one of VERBS


class UserRole(Base):
    """Multi-role, time-bound (Document §12)."""
    __tablename__ = "user_roles"
    id = Column(String, primary_key=True)
    user_id = Column(String, ForeignKey("users.id"))
    role_id = Column(String, ForeignKey("roles.id"))
    org_scope_id = Column(String)
    valid_from = Column(DateTime, default=datetime.utcnow)
    valid_to = Column(DateTime, nullable=True)


class AuthorityMembership(Base):
    """Active office appointment within a canonical organisation scope."""
    __tablename__ = "authority_memberships"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True, nullable=False)
    user_id = Column(String, ForeignKey("users.id"), index=True, nullable=False)
    org_scope_id = Column(String, ForeignKey("org_scopes.id"), index=True, nullable=False)
    office_n = Column(Integer, index=True, nullable=False)
    status = Column(String, index=True, default="active")
    active_from = Column(DateTime, default=datetime.utcnow, nullable=False)
    active_to = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class RolePermission(Base):
    __tablename__ = "role_permissions"
    id = Column(String, primary_key=True)
    role_id = Column(String)
    office_n = Column(Integer)
    action = Column(String)
    authority = Column(String)          # FULL/LIMITED/VIEW/... from RBAC matrix


class Delegation(Base):
    """Time-bound, scoped, revocable, audited (Document §2, §12)."""
    __tablename__ = "delegations"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    from_user = Column(String)
    to_user = Column(String)
    authority = Column(String)          # action or '*'
    scope_ref = Column(String)
    limit = Column(Float, nullable=True)
    start = Column(DateTime)
    end = Column(DateTime)
    status = Column(String, default="active")   # active/revoked/expired
    reason = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)


class DelegationPolicy(Base):
    """Catalog of delegation subjects and their authority mapping."""
    __tablename__ = "delegation_policies"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    policy_key = Column(String, unique=True, index=True)
    policy_type = Column(String, index=True)
    subject = Column(String)
    authority = Column(String)
    action = Column(String, default="approve")
    resource_scope = Column(Text, default="")
    default_limit = Column(Float, nullable=True)
    delegated_to_type_default = Column(String, default="Individual")
    icon = Column(String, default="shield")
    sort_order = Column(Integer, default=0)
    active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class DelegationProfile(Base):
    """Presentation metadata for a concrete delegation grant."""
    __tablename__ = "delegation_profiles"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    delegation_id = Column(String, ForeignKey("delegations.id"), unique=True, index=True)
    policy_key = Column(String, index=True, default="")
    policy_type = Column(String, index=True, default="")
    subject = Column(String, default="")
    reference_code = Column(String, unique=True, index=True)
    delegated_to_type = Column(String, default="Individual")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class DelegationOption(Base):
    """DB-backed option catalog for delegation form controls."""
    __tablename__ = "delegation_options"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    group_key = Column(String, index=True)
    option_key = Column(String, index=True)
    label = Column(String)
    description = Column(Text, default="")
    sort_order = Column(Integer, default=0)
    active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class DelegationContext(Base):
    """Extended metadata for chairman delegation records."""
    __tablename__ = "delegation_contexts"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    delegation_id = Column(String, ForeignKey("delegations.id"), unique=True, index=True)
    policy_description = Column(Text, default="")
    scope_key = Column(String, default="")
    scope_label = Column(String, default="")
    access_key = Column(String, default="")
    access_label = Column(String, default="")
    review_frequency_key = Column(String, default="")
    review_frequency_label = Column(String, default="")
    notes = Column(Text, default="")
    attachment_name = Column(String, default="")
    attachment_mime_type = Column(String, default="")
    attachment_size = Column(Integer, nullable=True)
    attachment_data = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class ApprovalLimit(Base):
    __tablename__ = "approval_limits"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    scope_level = Column(String)
    process = Column(String)
    threshold = Column(Float)


class WorkflowInstance(Base):
    """A running approval workflow (Document §7, §10)."""
    __tablename__ = "workflow_instances"
    __table_args__ = (
        Index("ix_workflows_tenant_scope_updated", "tenant_id", "scope_level", "scope_ref", "updated_at"),
        Index("ix_workflows_tenant_initiator_updated", "tenant_id", "initiator_id", "updated_at"),
    )
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    process_key = Column(String)
    label = Column(String)
    office_n = Column(Integer)
    title = Column(String)              # human description of the request
    state = Column(String, default="draft")
    amount = Column(Float, nullable=True)
    initiator_id = Column(String)
    initiator_name = Column(String)
    current_stage = Column(Integer, default=0)   # index into approval chain
    scope_level = Column(String)
    scope_ref = Column(String, default="", index=True)
    version_no = Column(Integer, default=1, nullable=False)
    source_type = Column(String, default="", index=True)
    source_id = Column(String, default="", index=True)
    escalated = Column(Boolean, default=False)
    # Escalation is a persisted stage, not a UI inference from the process
    # matrix. This preserves Principal -> Campus Head -> VC hand-offs.
    escalation_to_office_n = Column(Integer, nullable=True, index=True)
    escalation_from_office_n = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class WorkflowProfile(Base):
    """Presentation metadata used by approval dashboards and request forms."""
    __tablename__ = "workflow_profiles"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    workflow_id = Column(String, ForeignKey("workflow_instances.id"), unique=True, index=True)
    semester_key = Column(String, index=True, default="")
    semester_label = Column(String, default="")
    category = Column(String, default="")
    reference_code = Column(String, unique=True, index=True)
    notes = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class Approval(Base):
    """Each decision on a workflow (Document §10)."""
    __tablename__ = "approvals"
    __table_args__ = (Index("ix_approvals_actor_workflow", "actor_id", "workflow_id"),)
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    workflow_id = Column(String, ForeignKey("workflow_instances.id"))
    actor_id = Column(String)
    actor_name = Column(String)
    stage = Column(Integer)
    stage_label = Column(String)
    decision = Column(String)           # ALLOW/DENY/RECOMMEND/ESCALATE
    authority = Column(String)
    reason = Column(String)
    created_at = Column(DateTime, default=datetime.utcnow)


class Notification(Base):
    __tablename__ = "notifications"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    user_id = Column(String, index=True)
    severity = Column(String, default="info")   # info/action/critical
    title = Column(String)
    body = Column(String)
    read = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class NotificationDelivery(Base):
    __tablename__ = "notification_deliveries"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    notification_id = Column(String, ForeignKey("notifications.id"), index=True)
    channel = Column(String, default="in_app")
    status = Column(String, default="pending")
    attempts = Column(Integer, default=0)
    last_error = Column(Text, default="")
    delivered_at = Column(DateTime, nullable=True)
    next_attempt_at = Column(DateTime, default=datetime.utcnow)
    created_at = Column(DateTime, default=datetime.utcnow)


class OutboundEmail(Base):
    """Durable SMTP queue, stored in the database that owns the event."""
    __tablename__ = "outbound_emails"
    __table_args__ = (Index("ix_outbound_email_due", "status", "available_at"),)
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True, nullable=False)
    event_key = Column(String, unique=True, nullable=False)
    notification_id = Column(String, nullable=True, index=True)
    recipient = Column(String, nullable=False)
    subject = Column(String, nullable=False)
    body = Column(Text, nullable=False)
    status = Column(String, nullable=False, default="queued")
    attempts = Column(Integer, nullable=False, default=0)
    available_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    locked_until = Column(DateTime, nullable=True)
    lease_token = Column(String, nullable=True)
    last_error = Column(String, default="")
    sent_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class AuditLog(Base):
    """Append-only, hash-chained (Document §2, §12)."""
    __tablename__ = "audit_logs"
    id = Column(Integer, primary_key=True, autoincrement=True)
    tenant_id = Column(String, index=True)
    actor = Column(String)
    actor_name = Column(String)
    office_n = Column(Integer)
    action = Column(String)
    entity = Column(String)
    prev_state = Column(String, default="")
    new_state = Column(String, default="")
    reason = Column(String, default="")
    ip = Column(String, default="0.0.0.0")
    device = Column(String, default="web")
    auth_level = Column(String, default="mfa")
    prev_hash = Column(String)
    hash = Column(String)
    created_at = Column(DateTime, default=datetime.utcnow)


class GovernancePolicy(Base):
    __tablename__ = "governance_policies"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    proposal_type = Column(String, unique=True, index=True)
    allowed_transitions_json = Column(Text, default="{}")
    required_reason_states_json = Column(Text, default="[]")
    reviewer_office_n = Column(Integer, nullable=True)
    active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class GovernanceDocument(Base):
    __tablename__ = "governance_documents"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    owner_entity_type = Column(String, index=True)
    owner_entity_id = Column(String, index=True)
    file_name = Column(String)
    mime_type = Column(String, default="application/octet-stream")
    size_bytes = Column(Integer, default=0)
    object_storage_key = Column(String)
    checksum = Column(String, unique=True)
    version = Column(Integer, default=1)
    access_scope = Column(String, default="governance")
    uploaded_by = Column(String)
    uploaded_at = Column(DateTime, default=datetime.utcnow)
    immutable = Column(Boolean, default=True)


class GovernanceNotification(Base):
    __tablename__ = "governance_notification_outcomes"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    notification_id = Column(String, nullable=True)
    workflow_id = Column(String, index=True)
    recipient_id = Column(String)
    event = Column(String)
    outcome = Column(String, default="queued")
    created_at = Column(DateTime, default=datetime.utcnow)


class ControlledAcademicRecord(Base):
    __tablename__ = "controlled_academic_records"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    record_type = Column(String, index=True)
    entity_ref = Column(String, index=True)
    version = Column(Integer, default=1)
    status = Column(String, default="effective")
    effective_from = Column(DateTime, nullable=True)
    effective_to = Column(DateTime, nullable=True)
    payload_json = Column(Text, default="{}")
    source_proposal_id = Column(String, index=True)
    created_by = Column(String)
    created_at = Column(DateTime, default=datetime.utcnow)


class TimetableExceptionWorkflow(Base):
    __tablename__ = "timetable_exception_workflows"
    id = Column(String, primary_key=True)
    tenant_id = Column(String, index=True)
    exception_id = Column(String, index=True)
    state = Column(String, default="detected")
    assigned_to = Column(String, default="")
    evidence_document_ids = Column(Text, default="[]")
    status_version = Column(Integer, default=0)
    reason = Column(Text, default="")
    updated_by = Column(String, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)
