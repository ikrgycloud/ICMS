"""Render only the authenticated faculty schedule returned by the portal."""
from io import BytesIO
from xml.sax.saxutils import escape
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle


def timetable_pdf(schedule):
    stream = BytesIO()
    styles = getSampleStyleSheet()
    paragraph = lambda value: Paragraph(escape(str(value or '')), styles['BodyText'])
    content = [Paragraph('Faculty Timetable', styles['Title']),
               paragraph(schedule['profile']['name']),
               paragraph(f"Week: {schedule['week_start']} to {schedule['week_end']}"), Spacer(1, 12)]
    rows = [[paragraph(value) for value in ['Date', 'Time', 'Subject / Class', 'Section / Details', 'Room']]]
    events = sorted(schedule.get('events', []), key=lambda event: (event.get('date', ''), event.get('time', '')))
    for event in events:
        values = [event.get('date'), ' - '.join(str(value) for value in (event.get('time'), event.get('end_time')) if value),
                  event.get('title'), event.get('detail'), event.get('location')]
        rows.append([paragraph(value) for value in values])
    if events:
        table = Table(rows, colWidths=[80, 90, 200, 230, 150], repeatRows=1)
        table.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#edf2f7')),
            ('GRID', (0, 0), (-1, -1), .5, colors.lightgrey), ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('TOPPADDING', (0, 0), (-1, -1), 7), ('BOTTOMPADDING', (0, 0), (-1, -1), 7)]))
        content.append(table)
    else:
        content.append(paragraph('No classes scheduled for this week.'))
    SimpleDocTemplate(stream, pagesize=landscape(A4), leftMargin=40, rightMargin=40,
                      title='Faculty Timetable').build(content)
    return stream.getvalue()
