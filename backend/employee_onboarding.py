"""College employment categories and appointment-specific registration fields."""
EMPLOYMENT_TYPES = ['Permanent', 'Probationary', 'Contract', 'Temporary', 'Visiting', 'Adjunct', 'Part-time', 'Guest', 'Outsourced', 'Consultant', 'Apprentice', 'Intern']
CATEGORY_OFFICES = {
    'Teaching and research': [10, 11, 12, 13, 14],
    'Academic leadership and administration': [3, 4, 5, 6, 7, 8, 9, 15, 16, 17, 18, 20, 21, 26, 35],
    'Library': [19], 'Finance and accounts': [22, 23], 'Human resources': [24, 25],
    'IT and technical services': [27], 'Facilities and maintenance': [29],
    'Hostel and residential services': [30], 'Transport': [31],
    'Procurement and stores': [32, 33], 'Security': [34],
}
CONTRACT_TYPES = {'Contract', 'Temporary', 'Visiting', 'Adjunct', 'Guest', 'Outsourced', 'Consultant', 'Apprentice', 'Intern'}


def validate_employment(details, office_n):
    from fastapi import HTTPException
    from datetime import date
    category = details.get('employee_category')
    if category and (category not in CATEGORY_OFFICES or office_n not in CATEGORY_OFFICES[category]):
        raise HTTPException(422, 'Choose a role belonging to the selected employee category')
    employment_type = details.get('employment_type')
    if employment_type not in EMPLOYMENT_TYPES:
        raise HTTPException(422, 'Choose a valid employment type')
    if employment_type in CONTRACT_TYPES:
        try:
            end = date.fromisoformat(str(details.get('contract_end_date', '')))
            start = date.fromisoformat(str(details.get('joining_date', '')))
            if end < start:
                raise ValueError()
        except ValueError:
            raise HTTPException(422, 'Contract / appointment end date is required and must be on or after joining')
    if employment_type == 'Outsourced' and not str(details.get('agency_name', '')).strip():
        raise HTTPException(422, 'Agency / contractor name is required for outsourced employees')
