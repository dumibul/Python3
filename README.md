# Python3

# prepared_diff

`prepared_diff.py` — утилита для сравнения **двух файлов** с помощью `difflib`, но с важным улучшением: перед сравнением к файлам можно применить **“препарат” (фильтр)**, который преобразует содержимое в более удобный для сравнения вид.  
Подходит и для текста, и для бинарных файлов (через hex-дамп).

## Возможности

- Определяет **MIME-тип** входных файлов через `mimetypes` (или берёт из командной строки).
- Если передать **один файл**, выводит его MIME-тип и завершает работу.
- Поддерживает **фильтры/препараты**:
  - фильтр может обрабатывать **каждый файл отдельно** (`mode=each`) или **оба сразу** (`mode=both`).
- Умеет выводить diff в форматах:
  - `unified` (по умолчанию), `context`, `ndiff`, `html`.
- Для HTML можно настраивать перенос строк (`wrapcolumn`) и `tabsize`.
- Может вместо diff вывести **метрику похожести** (`ratio`, `quick_ratio`, `real_quick_ratio`).
- Поддерживает **пользовательские фильтры** из каталога `~/.prepared_diff/filters` (кроссплатформенно через `Path.home()`), либо из другого каталога через ключ.
- Умеет показать список фильтров для конкретного MIME-типа или для всех типов.

## Требования

- Python **3.9+** (используется `ast.unparse()` и `BooleanOptionalAction`).

## Быстрый старт

Сравнить два файла обычным `difflib` (как в примере из документации):

Быстрые примеры:
  - prepared_diff.py a.txt b.txt
  - prepared_diff.py one.py
  - prepared_diff.py --type text/plain a.bin b.bin
  - prepared_diff.py --filter python_reformat a.py b.py
  - prepared_diff.py --diff html --wrap 120 a.txt b.txt > diff.html
  - prepared_diff.py --metric quick a.txt b.txt
  - prepared_diff.py --filters a.py
  - prepared_diff.py --filters-all
  - prepared_diff.py --write-examples

  ```bash
python prepared_diff.py a.txt b.txt 
