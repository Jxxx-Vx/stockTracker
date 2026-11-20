"""Behaviour of web/js/tables.js (addendum A22), run in Node: sorting on the payload's own values (numbers as
numbers, missing values last either way, ties kept in the server's order), the saved sort read back only when
it is valid, and the search matching. Skipped when Node isn't installed; the page itself is checked by eye."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

TABLES = Path(__file__).resolve().parent.parent / "web" / "js" / "tables.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="Node isn't installed")

SCRIPT = r"""
const t = await import(process.argv[2]);
const memory = (start = {}) => {
  const items = { ...start };
  return { getItem: k => (k in items ? items[k] : null), setItem: (k, v) => { items[k] = String(v); },
    removeItem: k => { delete items[k]; }, items };
};
const broken = { getItem() { throw new Error('denied'); }, setItem() { throw new Error('denied'); }, removeItem() { throw new Error('denied'); } };
const rows = [
  { s: 'B', v: 10 }, { s: 'a', v: null }, { s: 'C', v: 9.5 }, { s: 'd', v: 100 }, { s: 'E', v: NaN }, { s: 'f', v: 10 },
  { s: 'g', v: undefined }, { s: 'h', v: -3 },
];
const valueOf = (r, col) => (col === 'v' ? r.v : r.s);
const order = sort => t.sortRows(rows, sort, valueOf).map(r => r.s).join('');
const keys = ['v', 's'];
const read = raw => t.readSort('x', keys, memory(raw === undefined ? {} : { 'stocktracker.sort.x': raw }));
const saved = memory();
t.writeSort('x', { col: 'v', dir: 'asc' }, saved);
const afterWrite = { ...saved.items };
t.writeSort('x', null, saved);
const out = {
  none: order(null),
  numAsc: order({ col: 'v', dir: 'asc' }),
  numDesc: order({ col: 'v', dir: 'desc' }),
  textAsc: order({ col: 's', dir: 'asc' }),
  textDesc: order({ col: 's', dir: 'desc' }),
  mixed: t.sortRows([{ v: '9' }, { v: 10 }, { v: 2 }], { col: 'v', dir: 'asc' }, r => r.v).map(r => r.v),
  bools: t.sortRows([{ v: false }, { v: true }, { v: null }, { v: false }], { col: 'v', dir: 'desc' }, r => r.v).map(r => r.v),
  same: t.sortRows(rows, null, valueOf) !== rows,
  readValid: read(JSON.stringify({ col: 'v', dir: 'desc' })),
  readMissing: read(undefined),
  readGarbage: [
    read('{not json'), read('null'), read('[]'), read('"v"'), read('42'),
    read(JSON.stringify({ col: 'nope', dir: 'asc' })), read(JSON.stringify({ col: 'v', dir: 'up' })),
    read(JSON.stringify({ col: 'toString', dir: 'asc' })), read(JSON.stringify({ col: ['v'], dir: 'asc' })),
    read(JSON.stringify({ col: 'v' })),
  ],
  readBroken: t.readSort('x', keys, broken),
  writeBroken: (() => { try { t.writeSort('x', { col: 'v', dir: 'asc' }, broken); return 'ok'; } catch { return 'threw'; } })(),
  afterWrite, afterClear: saved.items,
  next: [
    t.nextSort(null, 'v', 'desc'), t.nextSort({ col: 'v', dir: 'desc' }, 'v', 'desc'),
    t.nextSort({ col: 'v', dir: 'asc' }, 'v', 'desc'), t.nextSort({ col: 'v', dir: 'asc' }, 's', 'asc'),
  ],
  query: [t.normalize('  NvDa '), t.normalize(null), t.normalize(undefined)],
  hasText: [
    t.hasText('', 'X'), t.hasText('vd', 'NVDA', 'Nvidia'), t.hasText('nvid', 'NVDA', 'Nvidia Corp'), t.hasText('zz', 'NVDA', null),
  ],
  hasWords: [
    t.hasWords('', 'x'), t.hasWords('chips ai', 'AI chips rally'), t.hasWords('chip  RAL', 'AI chips rally'),
    t.hasWords('chips bust', 'AI chips rally'), t.hasWords('a', null),
  ],
};
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def results(tmp_path_factory) -> dict:
    script = tmp_path_factory.mktemp("node") / "check.mjs"
    script.write_text(SCRIPT, encoding="utf-8")
    done = subprocess.run(
        [NODE, str(script), TABLES.as_uri()], capture_output=True, text=True, encoding="utf-8", timeout=60
    )
    assert done.returncode == 0, done.stderr
    assert done.stderr == "", done.stderr
    return json.loads(done.stdout)


def test_without_a_sort_the_server_order_is_kept_in_a_copy(results):
    assert results["none"] == "BaCdEfgh"
    assert results["same"] is True


def test_numbers_sort_numerically_with_missing_values_last_both_ways(results):
    assert results["numAsc"] == "hCBfdaEg"  # ties (B, f at 10) keep the server's order
    assert results["numDesc"] == "dBfCh" + "aEg"


def test_text_sorts_case_insensitively(results):
    assert results["textAsc"] == "aBCdEfgh"
    assert results["textDesc"] == "hgfEdCBa"


def test_mixed_and_true_false_values(results):
    assert results["mixed"] == [2, 10, "9"]  # numbers before text
    assert results["bools"] == [True, False, False, None]


def test_a_saved_sort_is_read_back_only_when_valid(results):
    assert results["readValid"] == {"col": "v", "dir": "desc"}
    assert results["readMissing"] is None
    assert results["readGarbage"] == [None] * 10
    assert results["readBroken"] is None
    assert results["writeBroken"] == "ok"


def test_writing_and_clearing_a_sort(results):
    assert results["afterWrite"] == {"stocktracker.sort.x": json.dumps({"col": "v", "dir": "asc"}, separators=(",", ":"))}
    assert results["afterClear"] == {}


def test_clicking_a_header_sorts_then_reverses(results):
    assert results["next"] == [
        {"col": "v", "dir": "desc"},
        {"col": "v", "dir": "asc"},
        {"col": "v", "dir": "desc"},
        {"col": "s", "dir": "asc"},
    ]


def test_search_matching(results):
    assert results["query"] == ["nvda", "", ""]
    assert results["hasText"] == [True, True, True, False]
    assert results["hasWords"] == [True, True, True, False, False]


def test_every_script_of_ours_parses():
    """A stray quote in one module stops the whole page loading, so each of our scripts must parse as a module."""
    import tempfile
    from pathlib import Path

    web = Path(__file__).resolve().parent.parent / "web"
    scripts = [web / "app.js", *sorted((web / "js").glob("*.js"))]
    with tempfile.TemporaryDirectory() as folder:
        for script in scripts:
            copy = Path(folder) / f"{script.stem}.mjs"
            copy.write_text(script.read_text(encoding="utf-8"), encoding="utf-8")
            done = subprocess.run([NODE, "--check", str(copy)], capture_output=True, text=True)
            assert done.returncode == 0, f"{script.name}: {done.stderr}"
