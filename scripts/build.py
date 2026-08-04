# -*- coding: utf-8 -*-
"""Заповнення колонки «Премія, грн.» за службовими записками + аркуш звірки."""
import openpyxl, unicodedata, difflib, collections
from openpyxl.styles import Font, PatternFill, Alignment
from memos import MEMOS

SRC = '/root/.claude/uploads/40355790-40ea-5dfe-9e1b-c254f0495b46/483fc8fa-_________________.xls________2026.xlsx'
DST = '/home/user/claude-coins-agent/Премія_липень_2026_заповнено.xlsx'

TRANS = str.maketrans({'и':'i','і':'i','ї':'i','й':'i','ы':'i','е':'e','є':'e','э':'e',
                       'ґ':'г','ё':'e','ь':'', "'":'', '’':'', '`':'', '´':'', ' ':'', '-':''})
def norm(s):
    return unicodedata.normalize('NFC', str(s or '')).strip().lower().translate(TRANS)
def sim(a, b):
    return difflib.SequenceMatcher(None, norm(a), norm(b)).ratio()

wb = openpyxl.load_workbook(SRC)
ws = wb['Sheet1']
rows = []
for r in range(3, ws.max_row + 1):
    name = ws.cell(r, 2).value
    if not name or not str(name).strip():
        continue
    parts = str(name).strip().replace('.', '. ').split()
    rows.append({'row': r, 'full': str(name).strip(), 'surname': parts[0],
                 'inits': [p[0] for p in parts[1:] if p and p[0].isalpha()],
                 'dept': str(ws.cell(r, 3).value or ''), 'pos': str(ws.cell(r, 4).value or ''),
                 'cur': ws.cell(r, 5).value})

DEPT_ALIAS = {'ЦКК':'цех кабіно-кузовний','ЦЗМ':'цех зварювально-механічний',
 'ЦРЗВА':'цех ремонту та збирання вантажних автомобілів',
 'ЦРВСМ':'цех ремонту та виготовлення спеціальних машин','ДРД':'дільниця ремонту двигунів',
 'БОПтаЗ':'бюро організації праці та заробітної плати','ПЕВ':'планово-економічний відділ'}
def dept_score(md, xd):
    a, b = norm(DEPT_ALIAS.get(md, md)), norm(xd)
    if not a or not b: return 0.0
    if a in b or b in a: return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()
def memo_inits(t):
    t = str(t).strip()
    if not t: return []
    if '.' in t or (len(t) <= 4 and t.isupper()):
        return [p.strip()[0].lower() for p in t.replace('.', '. ').split() if p.strip()]
    return [t[0].lower()]
def score(memo, c):
    p, md, ms, mi_, mp, amt = memo
    s = sim(ms, c['surname'])
    if s < 0.72: return -1, {}
    mi, ci = memo_inits(mi_), [x.lower() for x in c['inits']]
    ini = 0.0
    if mi and ci:
        f = 1.0 if norm(mi[0]) == norm(ci[0]) else 0.0
        ini = f*0.65 + (1.0 if len(mi) > 1 and len(ci) > 1 and norm(mi[1]) == norm(ci[1]) else 0.0)*0.35 \
              if len(mi) > 1 and len(ci) > 1 else f
    d = dept_score(md, c['dept'])
    pos = difflib.SequenceMatcher(None, norm(mp), norm(c['pos'])).ratio() if mp else 0.0
    return s*3.0 + ini*2.0 + d*1.5 + pos*1.0, {'sur': round(s,3), 'ini': round(ini,2)}

assign = collections.defaultdict(list)   # excel row -> [memo, ...]
notes = []                               # (тип, рядок, текст)
unresolved = []

# ---- ручні рішення для випадків, які автоматика не закриває ----
MANUAL = {
    # (стор., прізвище, ініціали) -> номер рядка Excel або None (не заносити)
    (31, 'Нестеренко', 'М.О.'): 288,   # у таблиці «Нестеренко Н. О.», ЦРВСМ — єдиний Нестеренко в цеху
    (28, 'Боцман',   'О.В.'): None,    # у таблиці такого працівника немає
    (27, 'Граховська','Т.О.'): None,   # див. примітку: ймовірно та сама Гроховська Т.О. з ЦКК
    (21, 'Романов',  'О.М.'): 230,     # рядки 230 і 351 — дубль однієї особи, залишаємо 230
    (10, 'Орда',     'К.'):   304,     # рядки 304 і 305 — дубль однієї особи, залишаємо 304
    (1,  'Пузіков',  'Віктор'): None,  # 292000 закреслено -> 267000; різниця = рівно його 25000
}
REASON = {
    (28, 'Боцман', 'О.В.'): 'у переліку працівників такого прізвища немає взагалі',
    (27, 'Граховська', 'Т.О.'): 'у переліку є лише Гроховська Т. О. (ЦКК, машиніст крану) — '
                                'їй уже нараховано 5000 за запискою ЦКК (стор.2). Це та сама особа '
                                '(тоді разом 7000) чи інша, якої немає в переліку?',
    (1, 'Пузіков', 'Віктор'): 'у записці ЦКК підсумок 292000 закреслено і від руки виправлено на '
                              '267000; різниця — рівно 25000 Пузікова. Контрольний блок файлу '
                              '(рядок 483 «Іванченко») теж містить 267000. Тому суму не внесено.',
}
# суми записок, яких бракує в контрольному блоці файлу (рядки 465-500)
CONTROL_FIX = {474: ('Вереітін (Цибулько)', 3000), 479: ('Даниленко', 312000), 490: ('Олексюк', 349000)}

for memo in MEMOS:
    key = (memo[0], memo[2], memo[3])
    if key in MANUAL:
        tgt = MANUAL[key]
        if tgt is None:
            unresolved.append(memo)
        else:
            assign[tgt].append(memo)
        continue
    best, bestc, bestd = -1, None, None
    for c in rows:
        t, d = score(memo, c)
        if t > best: best, bestc, bestd = t, c, d
    if bestc and bestd.get('sur', 0) >= 0.8 and bestd.get('ini', 0) >= 0.6:
        assign[bestc['row']].append(memo)
    else:
        unresolved.append(memo)

# ---- запис сум ----
by_row = {c['row']: c for c in rows}
changed, added, kept, cleared = [], [], [], []
for r, memos in assign.items():
    c = by_row[r]
    total = sum(m[5] for m in memos)
    src = ', '.join(f'стор.{m[0]}' for m in memos)
    if c['cur'] is None or str(c['cur']).strip() == '':
        added.append((r, c, total, src))
    else:
        try: cur = float(str(c['cur']).replace(',', '.'))
        except ValueError: cur = None
        if cur is None or cur != float(total):
            changed.append((r, c, c['cur'], total, src))
        else:
            kept.append((r, c, total, src))
    ws.cell(r, 5).value = total

# ---- рядки без записки: премії немає ----
for c in rows:
    if c['row'] not in assign:
        if c['cur'] is not None and str(c['cur']).strip() != '':
            cleared.append((c['row'], c, c['cur']))
        ws.cell(row=c['row'], column=5).value = None

# ---- аркуш звірки ----
rep = wb.create_sheet('Звірка')
hdr = Font(bold=True); fill = PatternFill('solid', fgColor='DDEBF7')
rep.append(['Тип', 'Рядок', "Ім'я працівника", 'Підрозділ', 'Посада',
            'Було в Excel', 'Стало (за запискою)', 'Джерело / коментар'])
for cell in rep[1]:
    cell.font = hdr; cell.fill = fill
for r, c, cur, tot, src in sorted(changed):
    rep.append(['ВИПРАВЛЕНО', r, c['full'], c['dept'], c['pos'], cur, tot, src])
for r, c, tot, src in sorted(added):
    rep.append(['ВНЕСЕНО', r, c['full'], c['dept'], c['pos'], None, tot, src])
for r, c, cur in sorted(cleared):
    rep.append(['ОЧИЩЕНО', r, c['full'], c['dept'], c['pos'], cur, None,
                'у службових записках не знайдено'])
for m in unresolved:
    rep.append(['ПОТРЕБУЄ РІШЕННЯ', None, f'{m[2]} {m[3]}', m[1], m[4], None, m[5],
                f'стор.{m[0]} — ' + REASON.get((m[0], m[2], m[3]), 'немає відповідного рядка в переліку')])
# розбіжності у написанні прізвищ (записка vs перелік)
for r, memos in sorted(assign.items()):
    c = by_row[r]
    for m in memos:
        mi, ci = memo_inits(m[3]), [x.lower() for x in c['inits']]
        bad_sur = norm(m[2]) != norm(c['surname'])
        bad_ini = bool(mi and ci) and norm(mi[0]) != norm(ci[0])
        if bad_sur or bad_ini:
            rep.append(['НАПИСАННЯ ПІБ', r, c['full'], c['dept'], c['pos'], None, None,
                        f'у записці (стор.{m[0]}): «{m[2]} {m[3]}» — у переліку «{c["full"]}»'])
for r, c, tot, src in sorted(kept):
    rep.append(['ПІДТВЕРДЖЕНО', r, c['full'], c['dept'], c['pos'], tot, tot, src])
# дозаповнення контрольного блоку файлу (підсумки по записках, рядки 465-500)
for r, (who, val) in CONTROL_FIX.items():
    if ws.cell(r, 5).value in (None, ''):
        ws.cell(r, 5).value = val
        rep.append(['КОНТР. БЛОК', r, who, None, None, None, val,
                    'підсумок записки був порожній у контрольному блоці файлу — проставлено'])

widths = [18, 8, 26, 46, 52, 14, 20, 62]
for i, w in enumerate(widths, 1):
    rep.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
for row in rep.iter_rows(min_row=2):
    row[4].alignment = Alignment(wrap_text=True, vertical='top')
    row[7].alignment = Alignment(wrap_text=True, vertical='top')
rep.freeze_panes = 'A2'

wb.save(DST)

print('Внесено нових сум :', len(added))
print('Виправлено сум    :', len(changed))
print('Підтверджено      :', len(kept))
print('Очищено           :', len(cleared))
print('Не занесено       :', len(unresolved))
print('Разом премій, грн :', sum(sum(m[5] for m in v) for v in assign.values()))
print('Працівників з премією:', len(assign), 'із', len(rows))
print()
print('--- ВИПРАВЛЕНО ---')
for r, c, cur, tot, src in sorted(changed):
    print(f'  {r}: {c["full"]} | {c["dept"]} | {c["pos"]} | {cur} -> {tot} ({src})')
print('--- ОЧИЩЕНО ---')
for r, c, cur in sorted(cleared):
    print(f'  {r}: {c["full"]} | {c["dept"]} | {c["pos"]} | було {cur!r}')
print('--- НЕ ЗАНЕСЕНО ---')
for m in unresolved:
    print(f'  стор.{m[0]} {m[2]} {m[3]} | {m[1]} | {m[4]} | {m[5]} грн')
print('\nЗбережено:', DST)
