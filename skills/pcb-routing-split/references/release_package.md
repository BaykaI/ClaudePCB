# Комплект для производства и монтажа

Состав взят с хорошего ручного проекта и дополнен нормами Резонита. Собирать после того, как check_layout.py не даёт замечаний.

## Структура архива

```
01_Gerber/      Gerber X2 всех слоёв, PTH.drl и NPTH.drl раздельно, файл задания .gbrjob
02_Assembly/    перечень элементов (CSV или XLSX) с партномерами, файл координат CSV
03_Reference/   схема PDF, виды платы сверху и снизу (PNG), сборочный чертёж при наличии
04_Verification/ отчёты DRC и ERC в JSON, отчёт review_gerbers.py, контрольная сумма платы
README.txt      параметры заказа и вопросы к заводу
```

## Вывод из KiCad без GUI

```
kicad-cli pcb export gerbers -o 01_Gerber/ -l F.Cu,In1.Cu,In2.Cu,B.Cu,F.Mask,B.Mask,F.SilkS,B.SilkS,F.Paste,B.Paste,Edge.Cuts board.kicad_pcb
kicad-cli pcb export drill -o 01_Gerber/ --excellon-separate-th board.kicad_pcb
kicad-cli pcb export pos -o 02_Assembly/pos.csv --format csv --units mm board.kicad_pcb
kicad-cli pcb drc -o 04_Verification/drc.json --format json --severity-all --refill-zones board.kicad_pcb
```

Атрибуты X2 и цепи в Gerber не отключать: по ним работает review_gerbers.py. Слоёв In1/In2 на двухслойке нет. Файл задания .gbrjob kicad-cli пишет вместе с Gerber; толщину платы и фольгу в нём берёт из Physical Stackup, поэтому стек настроить до вывода (по умолчанию KiCad пишет 1,6 мм). Команда kicad-cli pcb drc есть начиная с KiCad 8. В KiCad 7 отчёт DRC даёт check_layout.py, а полигоны перед выводом Gerber залить в редакторе или скриптом.

## Проверка перед отправкой

```
python3 review_gerbers.py --dir <комплект> --out 04_Verification/review.md --png 04_Verification/review.png
```

Отправлять, когда в отчёте нет пунктов «исправить», а пункты «желательно» разобраны с пользователем.

## README.txt: что указать

- Количество плат, размер, число слоёв, толщина (1,5 мм у Резонита), фольга, материал, покрытие, цвет маски и маркировки, электроконтроль.
- Способ обработки контура: фрезеровка или скрайбирование. Фрезеровка обязательна, если разъём выходит за край.
- Монтаж: стороны, число позиций на каждой, DNP-позиции (их окна пасты исключить из трафарета), детали заказчика.
- Вопросы к заводу, которые проект не может решить сам: нестандартные пазы, толщина платы под конкретный разъём, контроль импеданса.
- Что не проверено: натурные испытания, тепловой режим, требования стандартов интерфейсов. Проверка DRC не подтверждает электрические требования USB, Ethernet и подобных интерфейсов.

## Отключённые проверки DRC

Перечислить в отчёте, какие проверки отключены и почему. Не отключать solder_mask_bridge, clearance, hole_clearance, copper_edge_clearance, unconnected_items. Отключение footprint_* и lib_footprint_* допустимо, если библиотеки проекта нестандартные, но причину записать.
