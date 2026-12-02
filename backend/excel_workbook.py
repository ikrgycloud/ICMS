"""Small, bounded XLSX reader/writer for ICMS import templates (no macros/formulas)."""
from io import BytesIO
from zipfile import ZipFile, BadZipFile, ZIP_DEFLATED
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape
from datetime import datetime, timedelta
import re

NS = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
MAIN = NS['m']
MAX_BYTES = 10 * 1024 * 1024
MAX_EXPANDED = 30 * 1024 * 1024
MAX_ROWS = 200


def column_name(index):
    result = ''
    while index:
        index, remainder = divmod(index - 1, 26)
        result = chr(65 + remainder) + result
    return result


def xml_text(value):
    value = str(value if value is not None else '')
    return escape(re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', value))


def workbook(sheets):
    """Write text cells, retaining leading zeros and treating =/+/-/@ as text."""
    output = BytesIO()
    with ZipFile(output, 'w', ZIP_DEFLATED) as archive:
        overrides = ''.join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' for i in range(1, len(sheets) + 1))
        archive.writestr('[Content_Types].xml', f'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>{overrides}</Types>')
        archive.writestr('_rels/.rels', '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        names, links = [], []
        for index, (name, rows) in enumerate(sheets.items(), 1):
            names.append(f'<sheet name="{escape(name)}" sheetId="{index}" r:id="rId{index}"/>')
            links.append(f'<Relationship Id="rId{index}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{index}.xml"/>')
            data = []
            for row_number, values in enumerate(rows, 1):
                cells = ''.join(f'<c r="{column_name(column)}{row_number}" t="inlineStr"><is><t xml:space="preserve">{xml_text(value)}</t></is></c>' for column, value in enumerate(values, 1) if value is not None)
                data.append(f'<row r="{row_number}">{cells}</row>')
            archive.writestr(f'xl/worksheets/sheet{index}.xml', f'<worksheet xmlns="{MAIN}"><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews><sheetFormatPr defaultColWidth="24" defaultRowHeight="15"/><sheetData>{"".join(data)}</sheetData></worksheet>')
        archive.writestr('xl/workbook.xml', f'<workbook xmlns="{MAIN}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>{"".join(names)}</sheets></workbook>')
        archive.writestr('xl/_rels/workbook.xml.rels', f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{"".join(links)}</Relationships>')
    return output.getvalue()


def read_workbook(content, include_sheets=None):
    include_sheets = include_sheets if include_sheets is not None else {'Data', 'ICMS Template'}
    if not content or len(content) > MAX_BYTES:
        raise ValueError('Upload an .xlsx workbook no larger than 10 MB')
    try:
        with ZipFile(BytesIO(content)) as archive:
            infos = archive.infolist()
            if len(infos) > 1000 or sum(info.file_size for info in infos) > MAX_EXPANDED:
                raise ValueError('Workbook is too large after decompression')
            if any(info.filename.endswith(('vbaProject.bin', 'externalLink1.xml')) for info in infos):
                raise ValueError('Macro-enabled workbooks and external links are not supported')
            def xml(name):
                raw = archive.read(name)
                if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
                    raise ValueError('Workbook XML declarations are not supported')
                return ET.fromstring(raw)
            shared = []
            if 'xl/sharedStrings.xml' in archive.namelist():
                shared = [''.join(text.text or '' for text in node.findall('.//m:t', NS)) for node in xml('xl/sharedStrings.xml').findall('m:si', NS)]
            date_styles = set()
            if 'xl/styles.xml' in archive.namelist():
                styles = xml('xl/styles.xml')
                custom = {int(node.attrib['numFmtId']): node.attrib.get('formatCode', '') for node in styles.findall('m:numFmts/m:numFmt', NS)}
                for index, style in enumerate(styles.findall('m:cellXfs/m:xf', NS)):
                    fmt = int(style.attrib.get('numFmtId', 0))
                    pattern = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]', '', custom.get(fmt, '')).lower()
                    if fmt in set(range(14, 23)) | set(range(27, 37)) | set(range(45, 48)) | set(range(50, 59)) or re.search(r'[ydhs]|m[/\-]m', pattern):
                        date_styles.add(index)
            book = xml('xl/workbook.xml')
            properties = book.find('m:workbookPr', NS)
            epoch = datetime(1904, 1, 1) if properties is not None and properties.attrib.get('date1904') in {'1', 'true'} else datetime(1899, 12, 30)
            relations = {node.attrib['Id']: node.attrib['Target'] for node in xml('xl/_rels/workbook.xml.rels')}
            output = {}
            for sheet in book.findall('m:sheets/m:sheet', NS):
                name = sheet.attrib['name']
                if name not in include_sheets:
                    continue
                target = relations[sheet.attrib['{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id']]
                target = target.lstrip('/') if target.startswith('/') else 'xl/' + target
                if '..' in target.split('/'):
                    raise ValueError('Invalid worksheet location')
                rows = []
                for node in xml(target).findall('m:sheetData/m:row', NS):
                    number = int(node.attrib.get('r', len(rows) + 1))
                    cells = {}
                    for cell in node.findall('m:c', NS):
                        ref = re.fullmatch(r'([A-Z]{1,3})([0-9]+)', cell.attrib.get('r', ''))
                        if not ref:
                            raise ValueError('Invalid worksheet cell address')
                        column = 0
                        for letter in ref[1]:
                            column = column * 26 + ord(letter) - 64
                        if column > 512:
                            raise ValueError('Workbook supports at most 512 columns')
                        if cell.find('m:f', NS) is not None:
                            raise ValueError(f'Row {number}: replace formulas with their values before uploading')
                        kind = cell.attrib.get('t')
                        if kind == 'e':
                            raise ValueError(f'Row {number}: correct the Excel error before uploading')
                        if kind == 'inlineStr':
                            value = ''.join(text.text or '' for text in cell.findall('m:is//m:t', NS))
                        else:
                            value = cell.findtext('m:v', '', NS)
                            if kind == 's':
                                value = shared[int(value)]
                            elif kind == 'b':
                                value = 'true' if value == '1' else 'false'
                            elif kind in {None, 'n'} and int(cell.attrib.get('s', -1)) in date_styles and value:
                                serial = float(value)
                                converted = epoch + timedelta(days=serial)
                                value = converted.strftime('%H:%M:%S' if converted.second else '%H:%M') if 0 <= serial < 1 else converted.isoformat(timespec='seconds') if serial % 1 else converted.date().isoformat()
                        if len(value) > 32767:
                            raise ValueError(f'Row {number}: a cell exceeds Excel text limits')
                        cells[column - 1] = value
                    if cells and any(str(value).strip() for value in cells.values()):
                        rows.append((number, cells))
                    if (name == 'Data' or name.startswith('Rows ')) and len(rows) > (MAX_ROWS if name == 'Data' else 2000) + 1:
                        raise ValueError(f'Upload at most {MAX_ROWS} non-empty Data rows and 2000 rows per repeating worksheet at a time')
                output[name] = rows
            return output
    except (BadZipFile, ET.ParseError, KeyError, IndexError, TypeError, OverflowError, RuntimeError) as error:
        raise ValueError('Invalid or unsupported .xlsx workbook. Download a fresh template.') from error
