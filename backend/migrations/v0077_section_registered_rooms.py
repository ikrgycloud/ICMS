"""Link student and course sections to registered campus rooms."""
VERSION = '0077_section_registered_rooms'


def upgrade(engine):
    from sqlalchemy import inspect, text
    for table in ('sections', 'student_sections'):
        columns = {column['name'] for column in inspect(engine).get_columns(table)}
        if 'room_id' not in columns:
            with engine.begin() as conn:
                conn.execute(text(f'ALTER TABLE {table} ADD COLUMN room_id VARCHAR REFERENCES campus_building_rooms(id)'))
