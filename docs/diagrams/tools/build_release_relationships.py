"""Build the compact ODS and evaluator ERDs from reviewed layouts and catalogue keys."""

import json
from pathlib import Path
from textwrap import fill
import xml.etree.ElementTree as ET

from export_svg import export


DIAGRAMS = Path(__file__).resolve().parents[1]
WIDTH = 1540
INK = '#183247'
BLUE = '#235983'
LIGHT = '#eef5f9'


class Sheet:
    def __init__(self, file, name, title, subtitle, height):
        page = ET.SubElement(file, 'diagram', id=name, name=title, attrib={'data-export': name + '.svg'})
        graph = ET.SubElement(page, 'mxGraphModel', page='1', grid='1', gridSize='10',
                              pageWidth=str(WIDTH), pageHeight=str(height))
        self.cells = ET.SubElement(graph, 'root')
        ET.SubElement(self.cells, 'mxCell', id='0')
        ET.SubElement(self.cells, 'mxCell', id='1', parent='0')
        self.boxes = {}
        self.text('title', title, 50, 32, 1440, 51, 38, True)
        self.text('subtitle', subtitle, 50, 94, 1440, 34)

    def vertex(self, name, value, x, y, width, height, style, parent='1'):
        cell = ET.SubElement(self.cells, 'mxCell', id=name, value=value, vertex='1', parent=parent, style=style)
        ET.SubElement(cell, 'mxGeometry', x=str(x), y=str(y), width=str(width), height=str(height),
                      attrib={'as': 'geometry'})

    def text(self, name, value, x, y, width, height, size=20, bold=False, align='left', parent='1'):
        self.vertex(name, value, x, y, width, height,
                    f'shape=text;html=0;whiteSpace=wrap;align={align};fontSize={size};'
                    f'fontColor={INK};fontStyle={int(bold)};fontFamily=Arial;', parent)

    def box(self, name, title, details, x, y, width=270, height=88):
        self.boxes[name] = (x, y, width, height)
        self.vertex(name, '', x, y, width, height,
                    f'shape=rectangle;rounded=0;fillColor={LIGHT};strokeColor={BLUE};strokeWidth=1.5;')
        self.text(name + '.title', title, 15, 9, width-30, 28, 21, True, parent=name)
        self.text(name + '.details', details, 15, 40, width-30, height-44, 17, parent=name)

    def edge(self, name, start, end, points, dashed=False):
        (sx, sy), (ex, ey) = points[0], points[-1]
        x, y, width, height = self.boxes[start]
        tx, ty, twidth, theight = self.boxes[end]
        style = (f'html=0;edgeStyle=segmentEdgeStyle;endArrow=none;startArrow=none;strokeColor={BLUE};'
                 f'strokeWidth=2;dashed={int(dashed)};exitPerimeter=0;entryPerimeter=0;'
                 f'exitX={(sx-x)/width};exitY={(sy-y)/height};'
                 f'entryX={(ex-tx)/twidth};entryY={(ey-ty)/theight};')
        edge = ET.SubElement(self.cells, 'mxCell', id=name, edge='1', parent='1', source=start,
                             target=end, style=style)
        geometry = ET.SubElement(edge, 'mxGeometry', relative='1', attrib={'as': 'geometry'})
        if len(points) > 2:
            bends = ET.SubElement(geometry, 'Array', attrib={'as': 'points'})
            for px, py in points[1:-1]:
                ET.SubElement(bends, 'mxPoint', x=str(px), y=str(py))

    def fk(self, name, parent, child, points, counts, labelled_at, fields=None):
        self.edge(name, parent, child, points)
        for end, count, (x, y) in zip(('parent', 'child'), counts, labelled_at):
            self.text(f'{name}.{end}', count, x, y, 60, 24, 17, True, 'center')
        if fields:
            label, x, y, width = fields
            self.text(name + '.field', label, x, y, width, 23, 15, align='center')


def ods_fk(sheet, catalogue, parent, child, fields, points, labels, field_label=None):
    table = catalogue[child]
    foreign_key, = (fk for fk in table['foreign_keys'] if fk['table'] == parent and fk['columns'] == list(fields))
    columns = set(foreign_key['columns'])
    optional = any(col['nullable'] for col in table['columns'] if col['name'] in columns)
    unique = any(key and set(key) <= columns for key in [table['primary_key'], *table['unique_keys']])
    sheet.fk(f'{child}.{"-".join(fields)}', parent, child, points,
             ('0..1' if optional else '1', '0..1' if unique else '0..N'), labels, field_label)


def ods_card(sheet, catalogue, table, x, y, width=270):
    key = ', '.join(catalogue[table]['primary_key'])
    details = fill(f'PK ({key})', width=33, break_long_words=False)
    sheet.box(table, table, details, x, y, width, height=88 + 18 * details.count('\n'))


def financing(file, ods):
    sheet = Sheet(file, '20-ods-financing-relationships', 'Lending ODS · financing relationships',
                  'Numbers at each end show participation under the installed foreign key. PK columns are shown in each table.', 925)
    for name, x, y, width in (
        ('User', 50, 180, 270), ('LoanRequest', 430, 180, 270), ('Loan', 810, 180, 270),
        ('Installment', 1190, 180, 300), ('BorrowerProfile', 50, 420, 270),
        ('RequestEvaluation', 430, 420, 270), ('Repayment', 810, 420, 270),
        ('RepaymentAllocation', 1190, 420, 300), ('OperationReceipt', 50, 665, 270),
        ('FundingCommitment', 430, 665, 270),
    ):
        ods_card(sheet, ods, name, x, y, width)

    for parent, child, fields, points, labels, label in (
        ('User', 'LoanRequest', ('BorrowerID',), [(320,224),(430,224)], [(315,195),(377,195)], ('BorrowerID',320,236,110)),
        ('LoanRequest', 'Loan', ('RequestID',), [(700,224),(810,224)], [(695,195),(757,195)], ('RequestID',700,236,110)),
        ('Loan', 'Installment', ('LoanID',), [(1080,224),(1190,224)], [(1075,195),(1137,195)], ('LoanID',1080,236,110)),
        ('User', 'BorrowerProfile', ('UserID',), [(185,268),(185,420)], [(185,274),(185,389)], ('UserID',193,326,77)),
        ('LoanRequest', 'RequestEvaluation', ('RequestID',), [(565,268),(565,420)], [(565,274),(565,389)], ('RequestID',565,326,102)),
        ('Loan', 'Repayment', ('LoanID',), [(945,268),(945,420)], [(945,274),(945,389)], ('LoanID',948,326,85)),
        ('Installment', 'RepaymentAllocation', ('LoanID','InstallmentNumber'), [(1340,268),(1340,420)], [(1340,274),(1340,389)], ('LoanID + InstallmentNumber',1103,326,232)),
        ('Repayment', 'RepaymentAllocation', ('LoanID','RepaymentNumber'), [(1080,464),(1190,464)], [(1075,436),(1137,436)], None),
        ('RequestEvaluation','FundingCommitment',('EvaluationID',),[(565,508),(565,665)],[(565,514),(565,634)],('EvaluationID',569,566,116)),
        ('OperationReceipt','FundingCommitment',('OperationID',),[(320,709),(430,709)],[(315,680),(377,680)],('OperationID',320,721,110)),
        ('LoanRequest','FundingCommitment',('RequestID',),[(678,268),(678,312),(745,312),(745,709),(700,709)],[(624,274),(698,716)],('RequestID',749,566,93)),
    ):
        ods_fk(sheet, ods, parent, child, fields, points, labels, label)
    sheet.text('allocation.join', 'Allocation also references Repayment by (LoanID, RepaymentNumber).', 810, 536, 680, 27, 17)
    sheet.text('rules', 'The credit workflow creates a Loan only after full funding. Exactly 3 or 6 installments is a transaction rule.',
               50, 805, 1440, 40)
    sheet.text('scope', 'Selected financing links. The physical ERD contains the complete columns, relationship inventory, and constraints.',
               50, 855, 1440, 40)


def controls(file, ods):
    sheet = Sheet(file, '21-ods-controls-relationships', 'Lending ODS · access and audit relationships',
                  'Selected controls. Each connector is an installed foreign key. Key columns are shown in each table.', 850)
    for name, x, y, width in (
        ('User',50,180,270), ('UserRole',430,180,270), ('Role',810,180,270), ('RolePermission',1190,180,300),
        ('AuditEvent',50,430,270), ('AuditChange',430,430,270), ('DelegationAsset',810,430,300), ('Permission',1190,430,300),
    ):
        ods_card(sheet, ods, name, x, y, width)

    sheet.box('other', 'Audit context', 'Acting role, initiator and operation\nare independent optional references.', 50, 650, 405, 125)
    sheet.box('delegation', 'Delegation and control records', 'Signer, checkout and phase use technical keys.\nControlChange records captured configuration writes.',
              515, 650, 480, 125)
    sheet.box('policy', 'Workflow and field metadata', 'Workflow policy links actions to permissions and states.\nField definitions and indicator values drive the forms.',
              1050, 650, 440, 125)

    for parent, child, fields, points, labels, label in (
        ('User','UserRole',('UserID',),[(320,224),(430,224)],[(315,195),(377,195)],('UserID',320,236,110)),
        ('Role','UserRole',('RoleCode',),[(810,224),(700,224)],[(757,195),(695,195)],('RoleCode',700,236,110)),
        ('Role','RolePermission',('RoleCode',),[(1080,224),(1190,224)],[(1075,195),(1137,195)],('RoleCode',1080,236,110)),
        ('Permission','RolePermission',('PermissionCode',),[(1340,430),(1340,268)],[(1340,400),(1340,275)],('PermissionCode',1344,330,140)),
        ('Permission','DelegationAsset',('PermissionCode',),[(1190,474),(1110,474)],[(1140,445),(1100,445)],None),
        ('User','AuditEvent',('ActorUserID',),[(185,268),(185,430)],[(185,275),(185,400)],('ActorUserID',190,331,116)),
        ('AuditEvent','AuditChange',('AuditEventID',),[(320,474),(430,474)],[(315,445),(377,445)],('AuditEventID',320,486,110)),
    ):
        ods_fk(sheet, ods, parent, child, fields, points, labels, label)
    sheet.text('asset.join', 'DelegationAsset joins to Permission on PermissionCode.', 810, 549, 680, 27, 17)


def history(file, ods):
    sheet = Sheet(file, '22-ods-history-relationships', 'Lending ODS · typed history mirrors',
                  'Dashed lines show capture from a live table into its typed mirror. These links are maintained by triggers.', 850)
    base_tables = ('BorrowerProfile', 'LoanRequest', 'RequestEvaluation', 'FundingCommitment',
                   'Loan', 'Installment', 'Repayment', 'RepaymentAllocation')
    for i, table in enumerate(base_tables):
        x, y = 50 + (i // 4) * 760, 166 + (i % 4) * 123
        mirror = table + 'History'
        assert ods[mirror]['primary_key'] == ['HistoryID']
        assert not any(fk['table'] == table for fk in ods[mirror]['foreign_keys'])
        sheet.box(table, table, 'Live row', x, y, 244, 82)
        sheet.box(mirror, mirror, 'PK (HistoryID)', x+371, y, 318, 82)
        sheet.edge(table+'.capture', table, mirror, [(x+244,y+41),(x+371,y+41)], dashed=True)
        sheet.text(table+'.label', 'Capture', x+254, y+13, 104, 23, 17, align='center')

    sheet.text('coverage', 'Validity intervals are [ValidFrom, ValidTo). OpenMarker allows one open version per business key.',
               50, 680, 1440, 34)
    sheet.text('continuity', 'PriorHistoryID links versions in capture logic. Copied business keys can remain in history after the live row is gone.',
               50, 731, 1440, 34)


def registry(file):
    sheet = Sheet(file, '23-evaluator-build-registry', 'Evaluator MySQL · build registry',
                  'The dedicated build_admin schema records installation and verification evidence for the release runner.', 760)
    sheet.box('BuildRun', 'BuildRun', 'PK (BuildRunID)\nTag, resolved SHA and outcome', 548, 175, 444, 112)
    sheet.box('BuildStep', 'BuildStep', 'PK (BuildRunID, StepNumber)\nUnique (BuildRunID, ScriptPath)\nScript hash and execution outcome', 50, 450, 430, 140)
    sheet.box('StoreVersion', 'StoreVersion', 'PK (BuildRunID, StoreName)\nEngine version and verification time', 548, 450, 444, 140)
    sheet.box('BuildObjectVersion', 'BuildObjectVersion', 'PK (BuildRunID, StoreName, ObjectSchema,\nObjectKind, ObjectName)\nPrior and observed definition hashes', 1060, 450, 430, 140)
    for child, points, labels in (
        ('BuildStep',[(548,230),(265,230),(265,450)],[(485,202),(265,420)]),
        ('StoreVersion',[(770,287),(770,450)],[(770,291),(770,420)]),
        ('BuildObjectVersion',[(992,230),(1275,230),(1275,450)],[(998,202),(1275,420)]),
    ):
        sheet.fk(child+'.run', 'BuildRun', child, points, ('1','0..N'), labels)
    sheet.text('registry.rule', 'Each child references BuildRun through BuildRunID. Verified object versions are selected from passed build runs.',
               50, 650, 1440, 38)


def main():
    ods = json.loads((DIAGRAMS / 'executable-model.json').read_text())['ods']
    file = ET.Element('mxfile', host='app.diagrams.net', type='device')
    financing(file, ods)
    controls(file, ods)
    history(file, ods)
    registry(file)
    ET.indent(file)
    path = DIAGRAMS / 'Release_Relationships.drawio'
    path.write_bytes(ET.tostring(file, encoding='utf-8', xml_declaration=True))
    for result in export(path):
        print(result.name)


if __name__ == '__main__':
    main()
