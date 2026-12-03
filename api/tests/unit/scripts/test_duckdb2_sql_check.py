"""What ``scripts/duckdb2-sql-check.py`` reports for a piece of SQL."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "duckdb2-sql-check.py"
_spec = importlib.util.spec_from_file_location("duckdb2_sql_check", SCRIPT)
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT list_transform(l, x -> x + 1)",
        "SELECT list_filter(l, (x) -> x > 1)",
        "SELECT list_reduce(l, (a, b) -> a + b, 0)",
        "SELECT FILTER(l, x -> x)",
        "SELECT [1, 2].list_transform(x -> x + 1)",
        "SELECT main.list_transform(l, x -> x)",
        'SELECT "list_transform"(l, (x -> x))',
        "SELECT list_transform(list_filter(l, lambda x: x > 1), y -> y)",
        "CREATE MACRO f(l) AS list_filter(l, x -> x > 1)",
        # sqlglot keeps these as text.
        "DESCRIBE SELECT list_filter(l, x -> x)",
        "EXPLAIN SELECT list_filter(l, x -> x)",
    ],
)
def test_an_arrow_lambda_is_reported(sql: str) -> None:
    assert check.reasons(sql) == [check.ARROW]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT list_transform(l, lambda x: x + 1)",
        "SELECT j -> 'a', j ->> 'a', lower(j -> 'a'), coalesce(j -> 'a', j)",
        "SELECT list_transform(j -> 'l', lambda x: x -> 'a')",
        "SELECT list_reduce(l, lambda a, b: a + b, j -> 'start')",
        "SELECT count(*) FILTER (WHERE j -> 'a' = '1') FROM t",
        "SELECT 'list_filter(l, x -> x)' -- list_filter(l, x -> x)",
    ],
)
def test_another_arrow_is_not(sql: str) -> None:
    assert check.reasons(sql) == []


@pytest.mark.parametrize("sql", ["SELECT a ~ 'x'", "SELECT a !~ 'x'", "SELECT a ~ 'x' AND ~b = 1"])
def test_a_regex_operator_is_reported(sql: str) -> None:
    assert check.reasons(sql) == [check.REGEX]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT ~a, (~a), NOT ~a = 1",
        "SELECT a ~~ 'x', a !~~ 'x', a SIMILAR TO 'x'",
        "SELECT regexp_matches(a, 'x'), regexp_full_match(a, 'x'), '~'",
    ],
)
def test_another_tilde_is_not(sql: str) -> None:
    assert check.reasons(sql) == []


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a // b",
        "SELECT a % b",
        "SELECT mod(a, b)",
        "SELECT divide(a, b)",
        "SELECT a % 0",
        "SELECT a % (2 - 2)",
        "SELECT a % 0.4::INT",
        "SELECT a % NULLIF(b, 1)",
        "SELECT [x // y for x in l]",
        "CREATE TABLE u AS SELECT a // b FROM t",
        # sqlglot keeps these as text.
        "SUMMARIZE SELECT a % b FROM t",
        "EXPLAIN SELECT a // 2",
    ],
)
def test_a_divisor_that_may_be_zero_is_reported(sql: str) -> None:
    assert check.reasons(sql) == [check.DIVISION]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a % 2, a // -2, a % (3), a % 2::INT, mod(a, 10), divide(a, 2)",
        "SELECT a % NULLIF(b, 0)",
        "SELECT TRY(a // b)",
        "SELECT a / b, 'a % b'",
        "SELECT * FROM t LIMIT 50%",
    ],
)
def test_a_divisor_that_is_never_zero_is_not(sql: str) -> None:
    assert check.reasons(sql) == []


def test_struct_position_is_reported() -> None:
    assert check.reasons("SELECT struct_position(r, 1)") == [check.STRUCT_POSITION]
    assert check.reasons("SELECT struct_indexof(r, 1)") == [check.STRUCT_POSITION]


@pytest.mark.parametrize("sql", ["SELECT FROM WHERE (", "SELECT " + "(" * 5000 + "1" + ")" * 5000])
def test_sql_that_does_not_parse_is_reported(sql: str) -> None:
    assert check.reasons(sql) == [check.UNREADABLE]


def test_an_arrow_lambda_is_found_in_sql_that_does_not_parse() -> None:
    assert check.reasons("SELECT apply(l, x -> x)") == [check.ARROW, check.UNREADABLE]
    assert check.reasons("SELECT 'open") == [check.UNREADABLE]


def test_a_script_is_read_statement_by_statement() -> None:
    assert check.reasons("LOAD x; SELECT 1; SELECT a ~ 'b'; SELECT a % b") == [
        check.REGEX,
        check.DIVISION,
    ]
    assert check.reasons("-- nothing yet") == check.reasons("") == []


def test_reading_sql_logs_none_of_it(caplog) -> None:
    check.reasons("EXPLAIN SELECT 'secret' // a")
    assert caplog.text == ""


def test_a_dashboards_sql_is_named_by_where_it_is() -> None:
    spec = {
        "pages": [{"id": "main", "widgets": [{"id": "total", "sql": "SELECT 1"}, {"id": "x"}]}],
        "parameters": {"region": {"source": {"sql": "SELECT 2"}}},
        "filters": ["sql"],
    }
    assert list(check._sql_in(spec)) == [
        ("pages.main.widgets.total", "SELECT 1"),
        ("parameters.region.source", "SELECT 2"),
    ]
    assert list(check._sql_in(None)) == []
