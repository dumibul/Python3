#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import ast
import binascii
import importlib.util
import mimetypes
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional, Sequence, Tuple

import difflib


# =========================
# Настройки по умолчанию
# =========================

USER_FILTER_DIR_DEFAULT = Path.home() / ".prepared_diff" / "filters"


# =========================
# Маленькие утилиты
# =========================

def eprint(*args: object) -> None:
    print(*args, file=sys.stderr)


def normalize_mime(m: str) -> str:
    # "text/plain; charset=utf-8" -> "text/plain"
    return m.split(";", 1)[0].strip().lower()


def guess_mime(path: Path) -> str:
    mt, _enc = mimetypes.guess_type(str(path))
    if mt:
        return normalize_mime(mt)
    # mimetypes иногда “не видит” .py — подстрахуемся
    if path.suffix.lower() == ".py":
        return "text/x-python"
    return "application/octet-stream"


def mime_matches(pattern: str, mime: str) -> bool:
    """
    pattern: */*, type/*, type/subtype
    """
    pattern = normalize_mime(pattern)
    mime = normalize_mime(mime)

    if pattern == "*/*":
        return True

    if "/" not in pattern or "/" not in mime:
        return False

    p_type, p_sub = pattern.split("/", 1)
    m_type, m_sub = mime.split("/", 1)

    if p_type != "*" and p_type != m_type:
        return False
    return p_sub == "*" or p_sub == m_sub


def split_lines(text: str) -> list[str]:
    return text.splitlines(keepends=True)


# =========================
# Представление файла
# =========================

@dataclass(frozen=True)
class FileView:
    path: Path
    mime: str
    raw: bytes
    text: str
    lines: list[str]


def load_file(path: Path, mime: str, encoding: str, errors: str) -> FileView:
    raw = path.read_bytes()
    text = raw.decode(encoding, errors=errors)
    return FileView(path=path, mime=mime, raw=raw, text=text, lines=split_lines(text))


# =========================
# Фильтры (“препараты”)
# =========================

EachFilter = Callable[[FileView], Sequence[str]]
BothFilter = Callable[[FileView, FileView], Tuple[Sequence[str], Sequence[str]]]


@dataclass(frozen=True)
class Filter:
    name: str
    description: str
    mimetypes: tuple[str, ...]          # */*, type/*, type/subtype
    mode: str                           # "each" or "both"
    apply_each: Optional[EachFilter] = None
    apply_both: Optional[BothFilter] = None
    source: str = "builtin"             # "builtin" or file path

    def applicable_to(self, mime: str) -> bool:
        return any(mime_matches(p, mime) for p in self.mimetypes)


class FilterRegistry:
    def __init__(self) -> None:
        self._filters: dict[str, Filter] = {}

    def add(self, f: Filter) -> None:
        # пользовательский фильтр с тем же именем может “перекрыть” builtin — это удобно
        self._filters[f.name] = f

    def get(self, name: str) -> Filter:
        try:
            return self._filters[name]
        except KeyError:
            raise KeyError(f"Неизвестный фильтр: {name!r}")

    def all(self) -> list[Filter]:
        return sorted(self._filters.values(), key=lambda x: (x.name, x.source))

    def for_mime(self, mime: str) -> list[Filter]:
        mime = normalize_mime(mime)
        return sorted(
            [f for f in self._filters.values() if f.applicable_to(mime)],
            key=lambda x: (x.name, x.source),
        )


# =========================
# Встроенные фильтры
# =========================

def f_python_reformat(fd: FileView) -> Sequence[str]:

    if not hasattr(ast, "unparse"):
        raise RuntimeError("Нужен Python 3.9+: ast.unparse() недоступен")
    tree = ast.parse(fd.text, filename=str(fd.path))
    out = ast.unparse(tree)
    if not out.endswith("\n"):
        out += "\n"
    return split_lines(out)


def f_dump_hex(fd: FileView, bytes_per_line: int = 1) -> Sequence[str]:

    if not fd.raw:
        return ["\n"]

    # hexlify даёт строку длиной 2 * len(raw). Разрежем её на пары.
    hex_str = binascii.hexlify(fd.raw).decode("ascii")
    chunk = max(1, int(bytes_per_line)) * 2
    return [hex_str[i:i + chunk] + "\n" for i in range(0, len(hex_str), chunk)]


def build_builtin_filters() -> FilterRegistry:
    reg = FilterRegistry()

    reg.add(Filter(
        name="python_reformat",
        description="Python: ast.parse() + ast.unparse()",
        mimetypes=("text/x-python",),
        mode="each",
        apply_each=f_python_reformat,
        source="builtin",
    ))

    reg.add(Filter(
        name="dump",
        description="Hex dump: 1 байт = 1 строка (устойчиво к вставкам/удалениям)",
        mimetypes=("*/*",),
        mode="each",
        apply_each=lambda fd: f_dump_hex(fd),
        source="builtin",
    ))

    return reg


# =========================
# Пользовательские фильтры
# =========================

def _ensure_lines(seq: Iterable[str]) -> list[str]:
    out: list[str] = []
    for s in seq:
        if not isinstance(s, str):
            s = str(s)
        out.append(s if s.endswith("\n") else (s + "\n"))
    return out


def _load_user_filter(path: Path) -> Optional[Filter]:
    """
    Простой API пользовательского фильтра (в .py):

      NAME = "my_filter"
      DESCRIPTION = "..."
      MIMETYPES = ["text/*", ...]      # default ["*/*"]
      MODE = "each" | "both"           # default "each"

      def transform(file: FileView) -> Iterable[str]                      # MODE="each"
      def transform_both(a: FileView, b: FileView) -> (iter, iter)        # MODE="both"
    """
    spec = importlib.util.spec_from_file_location(f"prepared_diff_user_{path.stem}", str(path))
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # запускаем код модуля

    name = getattr(mod, "NAME", None)
    if not isinstance(name, str) or not name.strip():
        return None

    desc = getattr(mod, "DESCRIPTION", "") or ""
    mimes = getattr(mod, "MIMETYPES", ["*/*"])
    if isinstance(mimes, str):
        mimes = [mimes]
    if not isinstance(mimes, (list, tuple)) or not all(isinstance(x, str) for x in mimes):
        mimes = ["*/*"]

    mode = getattr(mod, "MODE", "each")
    if mode not in ("each", "both"):
        mode = "each"

    if mode == "each":
        if not hasattr(mod, "transform"):
            return None

        def apply_each(fd: FileView) -> Sequence[str]:
            res = mod.transform(fd)
            if isinstance(res, str):
                return split_lines(res)
            return _ensure_lines(res)

        return Filter(
            name=name.strip(),
            description=str(desc),
            mimetypes=tuple(str(x) for x in mimes),
            mode="each",
            apply_each=apply_each,
            source=str(path),
        )

    # mode == "both"
    if not hasattr(mod, "transform_both"):
        return None

    def apply_both(a: FileView, b: FileView) -> Tuple[Sequence[str], Sequence[str]]:
        ra, rb = mod.transform_both(a, b)

        def norm(x: object) -> Sequence[str]:
            if isinstance(x, str):
                return split_lines(x)
            return _ensure_lines(x)  # type: ignore[arg-type]

        return norm(ra), norm(rb)

    return Filter(
        name=name.strip(),
        description=str(desc),
        mimetypes=tuple(str(x) for x in mimes),
        mode="both",
        apply_both=apply_both,
        source=str(path),
    )


def load_user_filters(reg: FilterRegistry, directory: Path) -> None:
    if not directory.exists() or not directory.is_dir():
        return

    for p in sorted(directory.glob("*.py")):
        try:
            f = _load_user_filter(p)
            if f:
                reg.add(f)
        except Exception as ex:
            eprint(f"[предупреждение] не удалось загрузить фильтр {p.name}: {ex}")


# =========================
# Пример фильтра для пользователя
# =========================

EXAMPLE_FILTER = r'''"""
Пример пользовательского фильтра prepared_diff.py

Идея: по регулярке “прячем” куски строки (например, пароль), заменяя на <REDACTED>.
Показывается для text/*.

Использование:
  python prepared_diff.py --filter regex_redact a.txt b.txt
"""

import re

NAME = "regex_redact"
DESCRIPTION = "Regex replace in each line -> <REDACTED> (demo)"
MIMETYPES = ["text/*"]
MODE = "each"

PATTERN = r"(password\s*=\s*)\S+"
_RX = re.compile(PATTERN, flags=re.IGNORECASE)

def transform(file):
    out = []
    for line in file.lines:
        out.append(_RX.sub(r"\\1<REDACTED>", line))
    return out
'''


def write_example_filter(dest_dir: Path) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    p = dest_dir / "regex_redact.py"
    if not p.exists():
        p.write_text(EXAMPLE_FILTER, encoding="utf-8")
    return p


# =========================
# Diff / метрика
# =========================

def _rx_linejunk(pattern: Optional[str]) -> Optional[Callable[[str], bool]]:
    if not pattern:
        return None
    r = re.compile(pattern)
    return lambda s: r.search(s) is not None


def _rx_charjunk(pattern: Optional[str]) -> Optional[Callable[[str], bool]]:
    if not pattern:
        return None
    r = re.compile(pattern)
    return lambda ch: r.search(ch) is not None


def make_diff(
    a: Sequence[str],
    b: Sequence[str],
    *,
    fmt: str,
    fromfile: str,
    tofile: str,
    n: int,
    wrap: int,
    tabsize: int,
    linejunk: Optional[Callable[[str], bool]],
    charjunk: Optional[Callable[[str], bool]],
) -> str:
    if fmt == "unified":
        return "".join(difflib.unified_diff(a, b, fromfile=fromfile, tofile=tofile, n=n))
    if fmt == "context":
        return "".join(difflib.context_diff(a, b, fromfile=fromfile, tofile=tofile, n=n))
    if fmt == "ndiff":
        return "".join(difflib.ndiff(a, b, linejunk=linejunk, charjunk=charjunk))
    if fmt == "html":
        hd = difflib.HtmlDiff(tabsize=tabsize, wrapcolumn=wrap, linejunk=linejunk, charjunk=charjunk)
        return hd.make_file(a, b, fromdesc=fromfile, todesc=tofile, context=False, numlines=n)
    raise ValueError(f"Неизвестный формат diff: {fmt}")


def similarity(
    a: Sequence[str],
    b: Sequence[str],
    *,
    kind: str,
    isjunk: Optional[Callable[[str], bool]],
    autojunk: bool,
) -> float:
    sm = difflib.SequenceMatcher(isjunk=isjunk, a=a, b=b, autojunk=autojunk)
    if kind == "ratio":
        return sm.ratio()
    if kind == "quick":
        return sm.quick_ratio()
    if kind == "real_quick":
        return sm.real_quick_ratio()
    raise ValueError(f"Неизвестный вид метрики: {kind}")


# =========================
# CLI
# =========================

HELP_EXAMPLES = """
Примеры:
  prepared_diff.py a.txt b.txt
  prepared_diff.py one.py
  prepared_diff.py --type text/plain a.bin b.bin
  prepared_diff.py --filter python_reformat a.py b.py
  prepared_diff.py --diff html --wrap 120 a.txt b.txt > diff.html
  prepared_diff.py --metric quick a.txt b.txt
  prepared_diff.py --filters a.py
  prepared_diff.py --filters text/plain
  prepared_diff.py --filters-all
  prepared_diff.py --write-examples
""".strip()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="prepared_diff",
        description="difflib + MIME-aware filters (“препараты”)",
        epilog=HELP_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    p.add_argument("files", nargs="*", metavar="FILE", help="1 файл: показать MIME и выйти; 2 файла: сравнить")

    # типы (англ + “человечные” алиасы)
    p.add_argument("--mime-type", "--type", dest="mime_type",
                   help="Принудительно задать MIME для обоих файлов (например, text/plain)")
    p.add_argument("--mime-type-a", "--type-a", dest="mime_type_a", help="MIME для первого файла")
    p.add_argument("--mime-type-b", "--type-b", dest="mime_type_b", help="MIME для второго файла")

    # фильтры
    p.add_argument("--filter", "--препарат", dest="filter_name",
                   help="Имя фильтра (препарата), который применить перед сравнением")
    p.add_argument("--filter-dir", "--каталог-фильтров", type=Path, default=USER_FILTER_DIR_DEFAULT,
                   help="Каталог с пользовательскими фильтрами (*.py)")

    # списки фильтров
    p.add_argument("--filters", "--list-filters", nargs="?", const="",
                   metavar="MIMETYPE_OR_FILE",
                   help=("Показать фильтры для MIME-типа и выйти. "
                         "Если аргумент не указан — берётся MIME по FILE1. "
                         "Если аргумент похож на путь и файл существует — берётся MIME этого файла."))
    p.add_argument("--filters-all", "--list-filters-all", action="store_true",
                   help="Показать все фильтры и выйти")
    p.add_argument("--write-examples", action="store_true",
                   help="Записать пример пользовательского фильтра в каталог по умолчанию и выйти")

    # diff
    p.add_argument("--diff", choices=("unified", "context", "ndiff", "html"), default="unified",
                   help="Формат вывода diff")
    p.add_argument("-n", type=int, default=3, help="Число строк контекста")
    p.add_argument("--wrap", "--wrapcolumn", dest="wrap", type=int, default=80,
                   help="HtmlDiff wrapcolumn (ширина переноса)")
    p.add_argument("--tabsize", type=int, default=8, help="HtmlDiff tabsize")

    # кодировка
    p.add_argument("--encoding", default="utf-8", help="Кодировка для чтения как текста")
    p.add_argument("--errors", choices=("strict", "ignore", "replace"), default="replace",
                   help="Как обрабатывать ошибки декодирования")

    # junk-настройки для ndiff/html
    p.add_argument("--linejunk", help="Regex: строки, считающиеся “мусором” (ndiff/html)")
    p.add_argument("--charjunk", help="Regex: символы, считающиеся “мусором” (ndiff/html)")

    # метрика
    p.add_argument("--metric", nargs="?", const="ratio", choices=("ratio", "quick", "real_quick"),
                   help="Вместо diff вывести метрику похожести (медленно на больших файлах!)")
    p.add_argument("--isjunk", help="Regex: строки, считающиеся мусором для метрики")
    p.add_argument("--autojunk", action=argparse.BooleanOptionalAction, default=True,
                   help="SequenceMatcher autojunk")

    # подписи
    p.add_argument("--fromfile", help="Подпись FILE1 в diff")
    p.add_argument("--tofile", help="Подпись FILE2 в diff")

    return p


def print_filters_for(reg: FilterRegistry, mime: str) -> None:
    mime = normalize_mime(mime)
    print(f"MIME: {mime}")
    fs = reg.for_mime(mime)
    if not fs:
        print("  (нет фильтров)")
        return
    for f in fs:
        pats = ", ".join(f.mimetypes)
        print(f"  - {f.name:16} [{f.mode}] ({pats}) — {f.description}  [{f.source}]")


def print_filters_all(reg: FilterRegistry) -> None:
    for f in reg.all():
        pats = ", ".join(f.mimetypes)
        print(f"{f.name}\n  mode: {f.mode}\n  mimetypes: {pats}\n  source: {f.source}\n  desc: {f.description}\n")


def main(argv: Optional[list[str]] = None) -> int:
    mimetypes.init()
    parser = build_parser()

    # если запустили вообще без аргументов — покажем help (человечнее, чем traceback/ошибка)
    if argv is None and len(sys.argv) == 1:
        parser.print_help(sys.stderr)
        return 2

    args = parser.parse_args(argv)

    reg = build_builtin_filters()
    load_user_filters(reg, args.filter_dir)

    if args.write_examples:
        p = write_example_filter(USER_FILTER_DIR_DEFAULT)
        print(p)
        return 0

    if args.filters_all:
        print_filters_all(reg)
        return 0

    # --filters [ARG]
    if args.filters is not None:
        target = args.filters

        # если аргумент не дали — берём FILE1
        if target == "":
            if not args.files:
                parser.error("--filters без аргумента требует FILE1")
            mt = guess_mime(Path(args.files[0]))
            print_filters_for(reg, mt)
            return 0

        # если похоже на путь и файл существует — MIME этого файла
        p = Path(target)
        if p.exists() and p.is_file():
            print_filters_for(reg, guess_mime(p))
            return 0

        # иначе считаем, что это MIME-строка
        print_filters_for(reg, target)
        return 0

    files = [Path(x) for x in args.files]

    if not files:
        parser.error("Нужен 1 или 2 файла, либо используйте --filters/--filters-all/--write-examples")

    if len(files) > 2:
        parser.error("Можно передать максимум 2 файла")

    a_path = files[0]
    b_path = files[1] if len(files) == 2 else None

    if not a_path.exists():
        parser.error(f"Файл не найден: {a_path}")
    if b_path is not None and not b_path.exists():
        parser.error(f"Файл не найден: {b_path}")

    # MIME-типы
    if args.mime_type:
        a_mime = b_mime = normalize_mime(args.mime_type)
    else:
        a_mime = normalize_mime(args.mime_type_a) if args.mime_type_a else guess_mime(a_path)
        b_mime = normalize_mime(args.mime_type_b) if args.mime_type_b else (guess_mime(b_path) if b_path else a_mime)

    # 1 файл → тип и выход
    if b_path is None:
        print(f"{a_path}: {a_mime}")
        return 0

    # читаем файлы
    a = load_file(a_path, a_mime, args.encoding, args.errors)
    b = load_file(b_path, b_mime, args.encoding, args.errors)

    a_lines: Sequence[str] = a.lines
    b_lines: Sequence[str] = b.lines

    # фильтр
    if args.filter_name:
        try:
            f = reg.get(args.filter_name)
        except KeyError as ex:
            eprint(ex)
            eprint("Доступные фильтры:", ", ".join(x.name for x in reg.all()) or "(нет)")
            return 2

        # только предупреждение (не запрет) — иногда специально хотят “не по MIME”
        if not f.applicable_to(a.mime) or not f.applicable_to(b.mime):
            eprint(f"[предупреждение] фильтр {f.name!r} может не подходить к MIME: {a.mime}, {b.mime}")

        if f.mode == "each":
            if f.apply_each is None:
                eprint(f"Фильтр {f.name!r} сломан: нет apply_each")
                return 2
            a_lines = f.apply_each(a)
            b_lines = f.apply_each(b)
        elif f.mode == "both":
            if f.apply_both is None:
                eprint(f"Фильтр {f.name!r} сломан: нет apply_both")
                return 2
            a_lines, b_lines = f.apply_both(a, b)
        else:
            eprint(f"Фильтр {f.name!r} сломан: неизвестный mode={f.mode!r}")
            return 2

    # метрика
    if args.metric:
        junk = _rx_linejunk(args.isjunk)
        val = similarity(a_lines, b_lines, kind=args.metric, isjunk=junk, autojunk=args.autojunk)
        print(f"{val:.12f}")
        return 0

    # diff
    fromlabel = args.fromfile or str(a_path)
    tolabel = args.tofile or str(b_path)

    linejunk = _rx_linejunk(args.linejunk)
    charjunk = _rx_charjunk(args.charjunk)

    out = make_diff(
        a_lines, b_lines,
        fmt=args.diff,
        fromfile=fromlabel,
        tofile=tolabel,
        n=args.n,
        wrap=args.wrap,
        tabsize=args.tabsize,
        linejunk=linejunk,
        charjunk=charjunk,
    )
    sys.stdout.write(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
