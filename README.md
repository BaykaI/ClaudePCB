# ClaudePCB

Скиллы Claude для работы «Программеры»: инструкции, справочники и скрипты, которые Claude подгружает, когда задача им подходит. Скилл — папка с файлом `SKILL.md` и тем, что он использует.

## Скиллы

Для KiCad 10 доступно [сравнение вариантов разводки](skills/pcb-routing-split/references/layout_quality.md). Включает локальный поиск примеров, проверку расстановки, упрощение разрешённых участков, DRC на копиях, оценку опорной меди и автономный просмотр цепей до и после правки.

| Скилл | Что делает | Требуется |
|---|---|---|
| [pcb-routing-split](skills/pcb-routing-split/SKILL.md) | Разводка печатных плат в KiCad под базовые нормы Резонита: Claude расставляет компоненты, рисует полигоны и запретные зоны, делит цепи между Freerouting и ручной разводкой, задаёт правила для дифпар, быстрых линий и СВЧ-трактов (справочник по СВЧ с разбором модуля на 5 ГГц). Проверяет плату, готовый комплект Gerber (KiCad, Altium) или файл `.kicad_pcb` любой версии 6–10 на типовые ошибки производства и монтажа | KiCad 7–10 с Python-модулем pcbnew; Freerouting 2.x; для проверки комплектов — Python 3.10+ и `gerbonara`, `shapely` (`matplotlib`, `lzstring` по желанию) |

При каждом выпуске [комплекта документации на плату](skills/pcb-routing-split/references/release_package.md) обязательны сборочные чертежи, спецификации и интерактивные 3D-сборки. Оформление КД выполняется совместно с [gost-drafting](https://github.com/BaykaI/ClaudeGOST).

В [репозитории плат](skills/pcb-routing-split/references/release_package.md#репозиторий-плат) действующие ревизии распределены по трём каталогам. В `PCB/` лежат проекты САПР, в `Документация/` — КД и 3D-сборки, в `К изготовлению/` — файлы для завода и монтажа. Предыдущие ревизии доступны в истории Git.

## Установка

**Codex (ветка `codex`).** Скопируйте `skills/pcb-routing-split` в каталог пользовательских навыков `~/.codex/skills/` или `$CODEX_HOME/skills/`, если задан `CODEX_HOME`. Пример запроса в чате: «Используй $pcb-routing-split, проверь этот Gerber-архив перед заказом». Выбор Python для KiCad и для анализа Gerber описан в [SKILL.md](skills/pcb-routing-split/SKILL.md).

**Claude (claude.ai, приложение).** Скачать `pcb-routing-split.skill` из последнего [релиза](../../releases) или из артефактов сборки в [Actions](../../actions) и загрузить в настройках скиллов (Settings → Capabilities → Skills), если это разрешено в организации.

**Claude Code.** Скопировать папку скилла:

```bash
# для всех проектов
cp -r skills/pcb-routing-split ~/.claude/skills/
# только для одного проекта
cp -r skills/pcb-routing-split <проект>/.claude/skills/
```

В Windows: `xcopy /E /I skills\pcb-routing-split %USERPROFILE%\.claude\skills\pcb-routing-split`.

## Сборка и проверка

```bash
python tools/build_skills.py            # проверить все скиллы и собрать dist/<имя>.skill
python tools/build_skills.py --check    # только проверка
python tools/build_skills.py pcb-routing-split
```

Проверка смотрит заголовок `SKILL.md` (имя совпадает с папкой, описание до 1024 символов без угловых скобок) и синтаксис всех скриптов Python. То же выполняет GitHub Actions на каждый push и pull request; готовые `.skill` лежат в артефактах сборки. Релиз с файлами `.skill` собирается сам, если поставить тег `vX.Y` (`git tag v2.1 && git push origin v2.1`) или создать релиз на GitHub (Releases → Draft a new release).

## Структура

```
skills/<имя>/
  SKILL.md        инструкция: заголовок name/description и порядок работы
  references/     справочники, которые Claude читает по ссылкам из SKILL.md
  scripts/        скрипты, которые Claude запускает
  templates/      шаблоны и примеры
tools/build_skills.py   проверка и упаковка
.github/workflows/      сборка в Actions
```

## Как добавить скилл

1. Папка `skills/<имя-через-дефис>/` с `SKILL.md`. В заголовке `name` — то же имя, `description` — одно-два предложения о том, когда скилл нужен: по нему Claude решает, подгружать ли скилл.
2. Длинные справочники — в `references/`, из `SKILL.md` давать ссылки, а не копировать текст: `SKILL.md` читается целиком при каждом вызове.
3. `python tools/build_skills.py --check`, затем pull request.
4. Запись в [CHANGELOG.md](CHANGELOG.md) и строка в таблице выше.

Сторонние скиллы в репозиторий не копировать без просмотра кода: скрипты скилла выполняются на машине пользователя.
