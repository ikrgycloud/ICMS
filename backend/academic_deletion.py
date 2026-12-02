"""Conservative, transactional deletion of unused academic master records."""
import json

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from core import write_audit
from models import Base, WorkflowInstance


def delete_unused_academic_record(session, model, identifier, ctx, kind, actor_name):
    row = (session.query(model)
           .filter(model.id == identifier, model.tenant_id == ctx['tenant_id'])
           .with_for_update().first())
    if row is None:
        raise HTTPException(404, f'{kind.replace("_", " ").capitalize()} not found')
    # Every declared inbound FK, including historical academic evidence. Even
    # a corrupt cross-tenant reference must block removal; expose no row data.
    dependencies = {}
    target = model.__table__
    for table in Base.metadata.tables.values():
        for fk in table.foreign_keys:
            if fk.column.table is target and fk.column.name == 'id':
                count = session.scalar(select(func.count()).select_from(table).where(fk.parent == identifier))
                if count:
                    dependencies[f'{table.name}.{fk.parent.name}'] = count
    sources = {'programme': ('programme', 'program'), 'course': ('course',),
               'course_offering': ('course_offering', 'offering'), 'section': ('section',)}
    count = session.query(WorkflowInstance.id).filter(
        WorkflowInstance.source_id == identifier, WorkflowInstance.source_type.in_(sources[kind])).count()
    if count:
        dependencies['workflow_instances.source_id'] = count
    if dependencies:
        raise HTTPException(409, {'message': 'Referenced academic records must be retained. Archive or resolve dependencies first.',
                                  'dependencies': dependencies})
    before = {column.name: getattr(row, column.name) for column in target.columns}
    try:
        session.delete(row)
        audit = write_audit(session, ctx['sub'], actor_name, ctx['office_n'], f'academics.{kind}.delete',
                            f'{kind}:{identifier}', json.dumps(before, default=str, sort_keys=True), 'DELETED',
                            'Deleted unused academic master record', auth_level=ctx.get('auth_level', 'password'), commit=False)
        audit.tenant_id = ctx['tenant_id']
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, 'This academic record is still referenced and cannot be deleted') from None
    except Exception:
        session.rollback()
        raise
    return {'ok': True}
