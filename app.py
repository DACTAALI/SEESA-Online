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