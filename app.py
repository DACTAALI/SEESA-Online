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
        meta_items.append(f"<b>Total Points:</b> {'N/A' if tp is None else tp}")
    if comment.get('conduct'):
        meta_items.append(f"<b>Discipline/Conduct:</b> {comment['conduct']}")
    else:
        meta_items.append("<b>Discipline/Conduct:</b> ____________________________")

    # Match the exact table & card styling used in your PDF generator
    body = '''
<style>
  .pdf-sheet {
    background: #fff;
    color: #111;
    padding: 24px 28px;
    border: 1px solid #d0d7de;
    border-radius: 6px;
    font-family: Arial, Helvetica, sans-serif;
    font-size: 13px;
    line-height: 1.45;
  }
  .pdf-header {
    display: flex;
    align-items: center;
    gap: 16px;
    border-bottom: 2px solid #111;
    padding-bottom: 12px;
    margin-bottom: 14px;
  }
  .pdf-header img {
    width: 72px;
    height: 72px;
    object-fit: contain;
    flex-shrink: 0;
  }
  .pdf-school {
    flex: 1;
    text-align: center;
  }
  .pdf-school h2 {
    margin: 0;
    font-size: 18px;
    text-transform: uppercase;
  }
  .pdf-school p {
    margin: 2px 0;
    font-size: 12px;
  }
  .pdf-title {
    text-align: center;
    font-size: 14px;
    font-weight: bold;
    margin: 12px 0;
    text-transform: uppercase;
  }
  .pdf-meta {
    margin: 4px 0;
    font-size: 12.5px;
  }
  .pdf-table {
    width: 100%;
    border-collapse: collapse;
    margin-top: 12px;
    font-size: 12px;
  }
  .pdf-table th,
  .pdf-table td {
    border: 1px solid #222;
    padding: 6px 8px;
  }
  .pdf-table th {
    background: #f3f4f6;
    font-weight: bold;
    text-align: left;
  }
  .pdf-footer-meta {
    margin-top: 12px;
    font-size: 12.5px;
  }
  .pdf-comments p {
    margin: 8px 0;
  }
  .pdf-signatures {
    display: flex;
    justify-content: space-between;
    gap: 24px;
    margin-top: 24px;
    font-size: 12.5px;
  }
</style>

<h1>Report preview</h1>
<section class="panel">
  <div class="pdf-sheet">
    <div class="pdf-header">
      <img src="{{url_for('report_badge')}}" alt="School Badge" onerror="this.style.display='none'">
      <div class="pdf-school">
        <h2>{{school}}</h2>
        <p>{{address}}</p>
        {% if motto %}<p style="font-style:italic">{{motto}}</p>{% endif %}
      </div>
    </div>

    <div class="pdf-title">
      {{term}} {{year}} — {{'MID TERM AND END OF TERM' if l.level == 'A-Level' else assessment}} REPORT CARD
    </div>

    <p class="pdf-meta">
      <b>Learner:</b> {{l.first_name}} {{l.last_name}} &nbsp;&nbsp;
      <b>Class:</b> {{l.class_name}} &nbsp;&nbsp;
      <b>Level:</b> {{l.level}}
    </p>
    <p class="pdf-meta">
      <b>Admission:</b> {{l.admission_no or ''}} &nbsp;&nbsp;
      <b>Index:</b> {{l.index_no or ''}} &nbsp;&nbsp;
      <b>Gender:</b> {{l.gender or ''}}
    </p>

    {% if l.level == 'A-Level' %}
    <table class="pdf-table">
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
          {% if loop.first %}<td rowspan="{{span}}" style="vertical-align:middle">{{r.subject}}</td>{% endif %}
          <td>{{d[0]}}</td>
          <td style="text-align:center">{{'' if d[1] is none else '%.1f'|format(d[1])}}</td>
          <td style="text-align:center">{{'' if d[2] is none else '%.1f'|format(d[2])}}</td>
          <td style="text-align:center">{{'' if d[3] is none else '%.1f'|format(d[3])}}</td>
          {% if loop.first %}<td rowspan="{{span}}" style="text-align:center;vertical-align:middle;font-weight:bold">{{r.grade}}</td>{% endif %}
          {% if loop.first %}<td rowspan="{{span}}" style="text-align:center;vertical-align:middle">{{r.description}}</td>{% endif %}
          {% if loop.first %}<td rowspan="{{span}}" style="text-align:center;vertical-align:middle">{{r.initials}}</td>{% endif %}
        </tr>
        {% endfor %}
      {% endfor %}
    </table>
    {% else %}
    <table class="pdf-table">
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

    <p class="pdf-footer-meta">{{meta_line|safe}}</p>

    <div class="pdf-comments">
      <p><b>Class teacher:</b> {{comment.teacher_comment or ''}}</p>
      <p><b>Head teacher:</b> {{comment.head_comment or ''}}</p>
    </div>

    <div class="pdf-signatures">
      <div>Class Teacher: ____________________________</div>
      <div>Head Teacher: ____________________________</div>
    </div>
  </div>

  <div class="actions" style="margin-top:16px">
    <a class="btn" href="{{url_for('learner_pdf',lid=l.id,year=year,term=term,assessment=assessment)}}">Download PDF</a>
    <a class="btn secondary" href="{{url_for('reports',level=l.level,class_name=l.class_name,year=year,term=term,assessment=assessment)}}">Back to reports</a>
  </div>
</section>
'''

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