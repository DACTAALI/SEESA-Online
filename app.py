def grade_point(grade):
    if grade is None:
        return 0
    g = str(grade).strip().upper()
    if not g:
        return 0
    return {
        'A': 6,
        'B': 5,
        'C': 4,
        'D': 3,
        'E': 2,
        'O': 1,
    }.get(g, 0)


def get_total_points(*grades):
    total_points = 0
    has_grade = False
    for g in grades:
        if g is not None and str(g).strip() != '':
            has_grade = True
            total_points += grade_point(g)
    if not has_grade:
        return None
    return total_points


def make_pdf(lid, year, term, assessment):
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
        from reportlab.lib import colors
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.enums import TA_CENTER
    except ImportError as exc:
        raise RuntimeError('reportlab is required to generate PDF report cards. Install it with: pip install reportlab') from exc

    data = report_data(lid, year, term, assessment)
    if not data:
        return None
    l, rows, comment = data
    out = io.BytesIO()
    styles = getSampleStyleSheet()
    story = [
        Paragraph(setting('school_name') or 'SEESA HIGH SCHOOL', styles['Title']),
        Paragraph(setting('school_address') or '', ParagraphStyle('SeesaAddr', parent=styles['Normal'], alignment=TA_CENTER)),
        Paragraph(setting('school_motto') or '', ParagraphStyle('SeesaMotto', parent=styles['Normal'], alignment=TA_CENTER)),
        Spacer(1, 10),
        Paragraph(f"{term} {year} — {'MID TERM AND END OF TERM' if l['level'] == 'A-Level' else assessment} REPORT CARD", styles['Heading2']),
        Paragraph(f"Learner: {l['first_name']} {l['last_name']} &nbsp;&nbsp; Class: {l['class_name']} &nbsp;&nbsp; Level: {l['level']}", styles['Normal']),
        Paragraph(f"Admission: {l['admission_no'] or ''} &nbsp;&nbsp; Index: {l['index_no'] or ''} &nbsp;&nbsp; Gender: {l['gender'] or ''}", styles['Normal']),
        Spacer(1, 10),
    ]
    style_cmds = [
        ('BACKGROUND', (0, 0), (-1, 0), colors.black),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('GRID', (0, 0), (-1, -1), .4, colors.grey),
        ('FONTSIZE', (0, 0), (-1, -1), 8),
        ('PADDING', (0, 0), (-1, -1), 6),
    ]
    if l['level'] == 'A-Level':
        table = [['SUBJECT', 'CODE', 'MID /20', 'END /80', 'TOTAL', 'GRADE', 'REMARK', 'INITIALS']]
        style_cmds.append(('ALIGN', (2, 0), (7, -1), 'CENTER'))
        for r in rows:
            details = r['details'] or [('', None, None, None)]
            start_row = len(table)
            paper_count = len(details)
            for i, d in enumerate(details):
                table.append([
                    r['subject'] if i == 0 else '',
                    d[0] or '',
                    '' if d[1] is None else f'{d[1]:.1f}',
                    '' if d[2] is None else f'{d[2]:.1f}',
                    '' if d[3] is None else f'{d[3]:.1f}',
                    r['grade'] if i == 0 else '',
                    r['description'] if i == len(details) - 1 else '',
                    r['initials'] if i == len(details) - 1 else '',
                ])
            end_row = len(table) - 1
            if paper_count > 1:
                style_cmds.append(('SPAN', (5, start_row), (5, end_row)))
                style_cmds.append(('VALIGN', (5, start_row), (5, end_row), 'MIDDLE'))
                style_cmds.append(('ALIGN', (5, start_row), (5, end_row), 'CENTER'))
            style_cmds.append(('FONTSIZE', (5, start_row), (5, end_row), 11))
            style_cmds.append(('FONTNAME', (5, start_row), (5, end_row), 'Helvetica-Bold'))
        widths = [115, 55, 52, 52, 50, 42, 136, 40]
    else:
        table = [['SUBJECT', 'MARK', 'GRADE', 'TEACHER REMARKS']]
        style_cmds.append(('ALIGN', (1, 0), (2, -1), 'CENTER'))
        for r in rows:
            row_idx = len(table)
            table.append([r['subject'], '' if r['total'] is None else f"{r['total']:.1f}", r['grade'] or '', r['description'] or ''])
            style_cmds.append(('FONTSIZE', (2, row_idx), (2, row_idx), 10))
            style_cmds.append(('FONTNAME', (2, row_idx), (2, row_idx), 'Helvetica-Bold'))
        widths = [190, 65, 65, 220]
    t = Table(table, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle(style_cmds))
    meta_lines = []
    if l['combination']:
        meta_lines.append(f"Combination: {l['combination']}")
    if l['level'] == 'A-Level':
        tp = comment.get('total_points')
        meta_lines.append(f"Total Point: {'N/A' if tp is None else tp}")
    if comment.get('conduct'):
        meta_lines.append(f"Discipline/Conduct: {comment['conduct']}")
    else:
        meta_lines.append("Discipline/Conduct: ____________________________")
    story += [
        t,
        Spacer(1, 10),
        Paragraph(' &nbsp;&nbsp;&nbsp; '.join(meta_lines), styles['Normal']),
        Spacer(1, 8),
        Paragraph('Class teacher: ' + (comment['teacher_comment'] or ''), styles['Normal']),
        Paragraph('Head teacher: ' + (comment['head_comment'] or ''), styles['Normal']),
        Spacer(1, 20),
        Paragraph('Class Teacher: ____________________________', styles['Normal']),
        Spacer(1, 10),
        Paragraph('Head Teacher: ____________________________', styles['Normal']),
    ]
    SimpleDocTemplate(out, pagesize=A4, rightMargin=25, leftMargin=25, topMargin=25, bottomMargin=25).build(story)
    out.seek(0)
    return out