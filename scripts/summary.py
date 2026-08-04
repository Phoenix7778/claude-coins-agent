# -*- coding: utf-8 -*-
"""Зведення: сума премії по кожній службовій записці / підрозділу."""
import collections, openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from memos import MEMOS

XLSX = '/home/user/claude-coins-agent/Премія_липень_2026_заповнено.xlsx'

# сторінки -> (№, автор записки, підрозділ / кого преміюють, підтвердження, примітка)
DOC = [
 ('1-2',  'Іванченко Д., нач. ЦКК',            'Цех кабіно-кузовний (ЦКК)',                        'підсумок у записці + контр. блок'),
 ('3',    'Цибулько О., нач. служби охорони',  'Служба охорони',                                    'підсумок у записці + контр. блок'),
 ('4',    'Іванчук Л., в.о. гол. інженера',    'Транспортна дільниця',                              'контр. блок'),
 ('5',    'Рак В., нач. ДРД',                  'Дільниця ремонту двигунів (ДРД)',                   'підсумок у записці + контр. блок'),
 ('6',    'Баляниця С., нач. БТП',             'Бюро тендерних процедур',                           'контр. блок'),
 ('7',    'Вербицька Н., нач. БОПтаЗ',         'Бюро організації праці та зарплати',                'контр. блок'),
 ('8',    'Коробка О., заст. дир. з вир-ва',   'Начальники цехів і дільниць',                       'контр. блок'),
 ('9',    'Гнетко В., нач. ВСГ',               'Відділ складського господарства',                   'контр. блок'),
 ('10',   'Гнучіх О., нач. ВЗтаСП',            'Відділ збуту та спецпоставок',                      'контр. блок'),
 ('11',   'Вейлер В., заст. дир. з комерції',  'Керівники комерційного блоку',                      'контр. блок'),
 ('12',   'Карпов Г., нач. ТВ',                'Технічне бюро',                                     'контр. блок'),
 ('13',   'Сербіна З., заст. дир. з фінансів', 'Бухгалтерія та планово-економічний відділ',         'контр. блок'),
 ('14',   'Вереітін С., заст. дир. з безпеки', 'Служба безпеки',                                    'контр. блок'),
 ('15',   'Мягкова М., нач. ВР',               'Відділ розвитку',                                   'контр. блок'),
 ('16',   'Падалко Т., нач. юрвідділу',        'Юридичний відділ',                                  'контр. блок'),
 ('17',   'Багрова С., нач. відділу кадрів',   'Відділ кадрів',                                     'контр. блок'),
 ('18',   'Іванчук Л., в.о. гол. інженера',    'Бюро управління непрофільними активами',            'контр. блок'),
 ('19',   'Пліско І., заст. дир. з розвитку',  'Управління (заступники директора, апарат)',         'контр. блок'),
 ('20',   'Буряк О., нач. ВОРЕ',               'Відділ обліку результатів експлуатації',            'контр. блок'),
 ('21-22','Іванчук Л., в.о. гол. інженера',    'Механічний відділ',                                 'контр. блок'),
 ('23',   'Пліско І., заст. дир. з розвитку',  'Нач. відділу розвитку та нач. технічного відділу',  'контр. блок'),
 ('24',   'Шеховцов М., нач. ВМЗ',             'Відділ менеджменту закупівель',                     'контр. блок'),
 ('25-26','Олексюк С., нач. ЦЗМ',              'Цех зварювально-механічний (ЦЗМ)',                  'підсумок у записці'),
 ('27-28','Даниленко О., нач. ЦРЗВА',          'Цех ремонту та збирання вантажних авто (ЦРЗВА)',    'підсумок у записці'),
 ('29',   'Вереітін С., заст. дир. з безпеки', 'Начальник служби охорони',                          'сума в тексті записки'),
 ('30-31','Дімітров О., нач. ЦРВСМ',           'Цех ремонту та вигот. спец. машин (ЦРВСМ)',         'підсумок у записці + контр. блок'),
]
PAGES = {d[0]: [int(x) for x in (d[0].split('-') if '-' in d[0] else [d[0]])] for d in DOC}
def pages_of(tag):
    if '-' in tag:
        a, b = tag.split('-'); return list(range(int(a), int(b) + 1))
    return [int(tag)]

# позиції, не рознесені по працівниках
EXCLUDED = {('1-2', 'Пузіков В. (25000) — підсумок записки виправлено від руки 292000 → 267000'),
            ('27-28', 'Граховська Т.О. (2000) і Боцман О.В. (8000) — немає відповідних рядків у переліку')}
EXC_SUM = {'1-2': 25000, '27-28': 10000}
EXC_TXT = {'1-2': 'Пузіков В. — 25 000 (підсумок записки від руки виправлено 292 000 → 267 000)',
           '27-28': 'Граховська Т.О. — 2 000, Боцман О.В. — 8 000 (немає в переліку працівників)'}

agg = collections.defaultdict(lambda: [0, 0])   # tag -> [осіб, сума]
for p, *_rest in MEMOS:
    amt = _rest[-1]
    for d in DOC:
        if p in pages_of(d[0]):
            agg[d[0]][0] += 1; agg[d[0]][1] += amt; break

table = []
for tag, author, unit, conf in DOC:
    n, s = agg[tag]
    exc = EXC_SUM.get(tag, 0)
    table.append({'tag': tag, 'author': author, 'unit': unit, 'n': n, 'sum': s,
                  'exc': exc, 'net': s - exc, 'conf': conf, 'note': EXC_TXT.get(tag, '')})

table_sorted = sorted(table, key=lambda x: -x['net'])

W = 62
print(f"{'Стор.':>6}  {'Підрозділ / кого преміюють':<48} {'Осіб':>5} {'За запискою':>13} {'До нарахув.':>13}")
print('-' * 92)
for t in table_sorted:
    print(f"{t['tag']:>6}  {t['unit'][:48]:<48} {t['n']:>5} {t['sum']:>13,} {t['net']:>13,}".replace(',', ' '))
print('-' * 92)
tot_n = sum(t['n'] for t in table); tot_s = sum(t['sum'] for t in table); tot_net = sum(t['net'] for t in table)
print(f"{'РАЗОМ':>6}  {'26 службових записок':<48} {tot_n:>5} {tot_s:>13,} {tot_net:>13,}".replace(',', ' '))
print()
print('ЄСВ 22%:', f'{round(tot_net*0.22):,}'.replace(',', ' '), '| з ЄСВ:', f'{round(tot_net*1.22):,}'.replace(',', ' '))

# ---------- аркуш у книзі ----------
wb = openpyxl.load_workbook(XLSX)
if 'Зведення по записках' in wb.sheetnames:
    del wb['Зведення по записках']
sh = wb.create_sheet('Зведення по записках', 1)
thin = Side(style='thin', color='B0B0B0')
bd = Border(left=thin, right=thin, top=thin, bottom=thin)
hdr = Font(bold=True, color='FFFFFF'); hf = PatternFill('solid', fgColor='4472C4')

sh.append(['Стор. PDF', 'Автор службової записки', 'Підрозділ / кого преміюють', 'Осіб',
           'Сума за запискою, грн', 'Не рознесено, грн', 'До нарахування, грн',
           'Частка, %', 'Середня на особу, грн', 'Підтвердження суми', 'Примітка'])
for c in sh[1]:
    c.font = hdr; c.fill = hf; c.border = bd
    c.alignment = Alignment(wrap_text=True, vertical='center', horizontal='center')

for t in table_sorted:
    sh.append([t['tag'], t['author'], t['unit'], t['n'], t['sum'], t['exc'] or None, t['net'],
               round(t['net'] / tot_net * 100, 2), round(t['net'] / t['n']) if t['n'] else None,
               t['conf'], t['note'] or None])

r = sh.max_row + 1
sh.append(['РАЗОМ', '26 службових записок', '', tot_n, tot_s, tot_s - tot_net, tot_net, 100.0,
           round(tot_net / tot_n), '', ''])
for c in sh[r]:
    c.font = Font(bold=True); c.fill = PatternFill('solid', fgColor='DDEBF7')
sh.append([])
sh.append(['', 'ЄСВ 22%', '', '', '', '', round(tot_net * 0.22)])
sh.append(['', 'Разом з ЄСВ', '', '', '', '', round(tot_net * 1.22)])
for rr in (sh.max_row - 1, sh.max_row):
    sh.cell(rr, 2).font = Font(bold=True); sh.cell(rr, 7).font = Font(bold=True)

for row in sh.iter_rows(min_row=2, max_row=r):
    for c in row: c.border = bd
    row[2].alignment = Alignment(wrap_text=True, vertical='center')
    row[1].alignment = Alignment(wrap_text=True, vertical='center')
    row[9].alignment = Alignment(wrap_text=True, vertical='center')
    row[10].alignment = Alignment(wrap_text=True, vertical='center')
for col, w in zip('ABCDEFGHIJK', [10, 30, 44, 7, 15, 15, 15, 9, 13, 24, 52]):
    sh.column_dimensions[col].width = w
for rr in range(2, sh.max_row + 1):
    for col in 'EFGI':
        sh[f'{col}{rr}'].number_format = '# ##0'
    sh[f'H{rr}'].number_format = '0.00'
sh.freeze_panes = 'A2'
wb.save(XLSX)
print('\nАркуш «Зведення по записках» додано до', XLSX)
