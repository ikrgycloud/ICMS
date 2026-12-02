"""Faculty offer PDF and confidential onboarding email composition."""
from decimal import Decimal
from io import BytesIO
from xml.sax.saxutils import escape
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle


def offer_pdf(institute, name, role, department, details):
    # Explicit allowlist: never copy credentials, bank details, ID documents or
    # the unrestricted registration dictionary into an employment letter.
    stream = BytesIO()
    styles = getSampleStyleSheet()
    teaching = details.get('employee_category', 'Teaching and research') == 'Teaching and research'
    title = 'Faculty Offer Letter' if teaching else 'Employee Offer Letter'
    content = [Paragraph(escape(institute.name), styles['Title']),
               Paragraph(escape(institute.address or institute.location), styles['Normal']),
               Spacer(1, 8 * mm), Paragraph(title, styles['Heading1']),
               Paragraph(f'Dear {escape(name)},', styles['Normal']), Spacer(1, 4 * mm),
               Paragraph(f'We offer you the position of {escape(role)} in {escape(department)}.', styles['Normal'])]
    fields = [('Employee category', details.get('employee_category')), ('Employment type', details.get('employment_type')), ('Joining date', details.get('joining_date')),
              ('Contract / appointment end date', details.get('contract_end_date')), ('Agency / contractor', details.get('agency_name')),
              ('Working hours / teaching load', details.get('working_hours')), ('Campus / office', details.get('work_site')),
              ('Work location', details.get('work_location')), ('Reporting manager', details.get('reporting_manager')),
              ('Probation period', details.get('probation')), ('Salary structure', details.get('salary_structure'))]
    for label, value in fields:
        if value:
            content.append(Paragraph(f'<b>{label}:</b> {escape(str(value))}', styles['Normal']))
    money = lambda key: Decimal(str(details.get(key) or '0'))
    rows = [['Salary component', 'Monthly (INR)', 'Annualized (INR)']]
    for label, key in [('Basic salary', 'basic_salary'), ('HRA', 'hra'), ('Other allowances', 'allowances'), ('Gross salary', 'gross_salary')]:
        amount = money(key)
        component_label = details.get('salary_component_labels', {}).get(key, label)
        rows.append([Paragraph(escape(component_label), styles['Normal']), f'{amount:,.2f}', f'{amount * 12:,.2f}'])
    table = Table(rows, colWidths=[75 * mm, 45 * mm, 45 * mm])
    table.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e8eef5')),
        ('GRID', (0, 0), (-1, -1), .5, colors.lightgrey), ('BOTTOMPADDING', (0, 0), (-1, -1), 8)]))
    content += [Spacer(1, 7 * mm), table, Spacer(1, 5 * mm),
        Paragraph('Amounts above are gross earnings before deductions. Annualized values are monthly earnings multiplied by 12; they are not a separate CTC or take-home salary commitment.', styles['Normal'])]
    for label, key in [('PF applicability', 'pf_applicable'), ('ESI applicability', 'esi_applicable'), ('Additional offer terms', 'offer_terms')]:
        if details.get(key):
            content.append(Paragraph(f'<b>{label}:</b> {escape(str(details[key]))}', styles['Normal']))
    content += [Spacer(1, 10 * mm), Paragraph('For ' + escape(institute.name), styles['Normal']),
                Paragraph('Authorized signatory: __________________', styles['Normal']),
                Spacer(1, 8 * mm), Paragraph('Employee acceptance: __________________    Date: __________________', styles['Normal'])]
    SimpleDocTemplate(stream, title=title, author=institute.name).build(content)
    return stream.getvalue()
