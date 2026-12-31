import pytest

from planflip.plans import brief, condition_words, has_parameters, interval, shape, split_sql


def node(kind, rows=1, children=(), **extra):
    return {"Node Type": kind, "Plan Rows": rows, "Plans": list(children), **extra}


def test_estimates_do_not_change_the_shape_but_steps_do():
    a = node("Hash Join", 10, [node("Seq Scan", 5, **{"Relation Name": "t"})])
    b = node("Hash Join", 99, [node("Seq Scan", 7, **{"Relation Name": "t"})])
    c = node("Nested Loop", 10, [node("Seq Scan", 5, **{"Relation Name": "t"})])
    assert shape(a) == shape(b) != shape(c)


def test_join_order_and_index_matter():
    x, y = node("Seq Scan", **{"Relation Name": "x"}), node("Seq Scan", **{"Relation Name": "y"})
    assert shape(node("Hash Join", 1, [x, y])) != shape(node("Hash Join", 1, [y, x]))
    assert shape(node("Index Scan", **{"Index Name": "i"})) != shape(node("Index Scan", **{"Index Name": "j"}))


def test_brief():
    assert brief(node("Hash Join", 1, [node("Seq Scan", **{"Relation Name": "t"}), node("Hash")])) == "Hash Join(Seq Scan t, Hash)"


@pytest.mark.parametrize("text, want", [
    ("select 1; select 2;", ["select 1", "select 2"]),
    ("select ';' ; select 'it''s;'", ["select ';'", "select 'it''s;'"]),
    ("-- a; b\nselect 1 /* ; */", ["select 1"]),
    ("select $$a;b$$; select $x$;$$;$x$", ["select $$a;b$$", "select $x$;$$;$x$"]),
    ('select ";" from t', ['select ";" from t']),
    (r"select e'\';' ; select 2", [r"select e'\';'", "select 2"]),
    ("select $1; select $2", ["select $1", "select $2"]),
    (" ;; \n-- only a comment", []),
])
def test_split_sql(text, want):
    assert split_sql(text) == want


def test_no_flips_seen_is_not_no_risk():
    low, high = interval(0, 50)
    assert low == 0 and 0.05 < high < 0.08
    low, high = interval(25, 50)
    assert low < 0.5 < high


def test_parameters_are_found_only_in_code():
    assert has_parameters("select * from t where a = $1")
    assert not has_parameters("select '$1', $x$ $2 $x$ -- $3")


def test_condition_words_skip_literals():
    words = condition_words(node("Seq Scan", 1, Filter="((owner = 7) AND (kind = 'secret'::text))"))
    assert {"owner", "kind"} <= words and "secret" not in words
