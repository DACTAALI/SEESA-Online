@app.route('/reports/<int:lid>/preview')
@login_required
def report_preview(lid):
    y = int(request.args.get('year') or date.today().year)
    t = request.args.get('term', 'TERM 1')
    a = request.args.get('assessment', 'END OF TERM')
    data = report_data(lid, y, t, a)
    if not data:
        abort(404)
    l, rows, comment = data

    meta_items = []
    if l['combination']:
        meta_items.append(f"<b>Combination:</b> {l['combination']}")
    if l['level'] == 'A-Level':
        tp = comment.get('total_points')
        meta_items.append(f"<b>Total Point:</b> {'N/A' if tp is None else tp}")
    if comment.get('conduct'):
        meta_items.append(f"<b>Discipline/Conduct:</b> {comment['conduct']}")
    else:
        meta_items.append("<b>Discipline/Conduct:</b> ____________________________")

    body = '''<h1>Report preview</h1>
<section class="panel">
  <div style="display:flex;align-items:flex-start;gap:14px">
    <img src="{{url_for('report_badge')}}" alt="SEESA Badge" style="width:76px;height:76px;object-fit:contain;flex-shrink:0" onerror="this.style.display='none'">
    <div style="flex:1;text-align:center">
      <h2 style="margin:0">{{school}}</h2>
      <p style="margin:4px 0">{{address}}</p>
      {% if motto %}<p style="margin:4px 0" class="muted">{{motto}}</p>{% endif %}
    </div>
  </div>
  <h3 style="margin-top:16px">{{term}} {{year}} — {{'MID TERM AND END OF TERM' if l.level == 'A-Level' else assessment}} REPORT CARD</h3>
  <p style="margin:4px 0"><b>Learner:</b> {{l.first_name}} {{l.last_name}} &nbsp;&nbsp; <b>Class:</b> {{l.class_name}} &nbsp;&nbsp; <b>Level:</b> {{l.level}}</p>
  <p style="margin:4px 0"><b>Admission:</b> {{l.admission_no or ''}} &nbsp;&nbsp; <b>Index:</b> {{l.index_no or ''}} &nbsp;&nbsp; <b>Gender:</b> {{l.gender or ''}}</p>
  <div class="tablewrap" style="margin-top:12px">
    {% if l.level == 'A-Level' %}
    <table class="report-table">
      <tr>
        <th>SUBJECT</th>
        <th>CODE</th>
        <th style="text-align:center">MID /20</th>
        <th style="text-align:center">END /80</th>
        <th style="text-align:center">TOTAL</th>
        <th style="text-align:center">GRADE</th>
        <th style="text-align:center">REMARK</th>
        <th style="text-align:center">INITIALS</th>
      </tr>
      {% for r in rows %}
        {% set span = r.details|length if r.details|length > 1 else 1 %}
        {% for d in r.details %}
        <tr>
          {% if loop.first %}<td rowspan="{{span}}" style="vertical-align:middle;font-size:15px">{{r.subject}}</td>{% endif %}
          <td style="font-size:15px">{{d[0]}}</td>
          <td style="text-align:center;font-size:15px">{{'' if d[1] is none else '%.1f'|format(d[1])}}</td>
          <td style="text-align:center;font-size:15px">{{'' if d[2] is none else '%.1f'|format(d[2])}}</td>
          <td style="text-align:center;font-size:15px">{{'' if d[3] is none else '%.1f'|format(d[3])}}</td>
          {% if loop.first %}<td rowspan="{{span}}" style="text-align:center;vertical-align:middle;font-size:18px;font-weight:bold">{{r.grade}}</td>{% endif %}
          {% if loop.first %}<td rowspan="{{span}}" style="text-align:center;vertical-align:middle;font-size:15px">{{r.description}}</td>{% endif %}
          {% if loop.first %}<td rowspan="{{span}}" style="text-align:center;vertical-align:middle;font-size:15px">{{r.initials}}</td>{% endif %}
        </tr>
        {% endfor %}
      {% endfor %}
    </table>
    {% else %}
    <table class="report-table">
      <tr>
        <th>SUBJECT</th>
        <th style="text-align:center">MARK</th>
        <th style="text-align:center">GRADE</th>
        <th>TEACHER REMARKS</th>
      </tr>
      {% for r in rows %}
      <tr>
        <td>{{r.subject}}</td>
        <td style="text-align:center">{{'' if r.total is none else '%.1f'|format(r.total)}}</td>
        <td style="text-align:center;font-weight:bold">{{r.grade}}</td>
        <td>{{r.description}}</td>
      </tr>
      {% endfor %}
    </table>
    {% endif %}
  </div>
  <p style="margin-top:12px">{{meta_line|safe}}</p>
  <p><b>Class teacher:</b> {{comment.teacher_comment}}</p>
  <p><b>Head teacher:</b> {{comment.head_comment}}</p>
  <p style="margin-top:20px">Class Teacher: ____________________________</p>
  <p>Head Teacher: ____________________________</p>
  <div class="actions">
    <a class="btn" href="{{url_for('learner_pdf',lid=l.id,year=year,term=term,assessment=assessment)}}">Download PDF</a>
    <a class="btn secondary" href="{{url_for('reports',level=l.level,class_name=l.class_name,year=year,term=term,assessment=assessment)}}">Back to reports</a>
  </div>
</section>'''

    return page(
        'Report preview',
        body,
        school=setting('school_name'),
        address=setting('school_address'),
        motto=setting('school_motto'),
        l=l,
        rows=rows,
        comment=comment,
        meta_line=' &nbsp;&nbsp;&nbsp; '.join(meta_items),
        term=t,
        year=y,
        assessment=a,
    )