"""Compare equivalent ways to build, change and parse engine URLs (#29).

Model fields and query mappings as plain tuples and dicts.  Expected states
never come from ``URL.create()`` or another URL operation under test: each
check starts from the model, and a result is only chained into the next
operation if it agrees with the model.

The generator builds URLs from scalar and sequence query values (including
empty and singleton tuples, lists and ``UserList`` instances), updates them
via pairs, a dict, ``set()`` and a query string with replace and append, and
removes names from lists, tuples, sets, iterators and generators.  It also
checks invalid field and query values, including a narrow contract check
that explicitly nested query sequences are rejected at the public boundary
(#13889) rather than accepted and failing later.

Query strings cannot distinguish a scalar from a singleton sequence or
express a zero-length sequence.  Round trips and query strings compare
normalized values on the wire and omit unrepresentable cases.  On branches
without the ``keep_blank_values`` option (2.1+), blank query values are
dropped by ``make_url()``, so those cases are skipped there.  On 2.0, which
does not quote the database portion (#11234), a database containing ``@``
or ``?`` cannot be represented in a rendered URL and is skipped there only.
Never use real connection details or load a dialect.
"""

from collections import UserList
from dataclasses import dataclass
import inspect
import random
import traceback
from urllib.parse import urlencode

import sqlalchemy
from sqlalchemy.engine import make_url
from sqlalchemy.engine import URL
from sqlalchemy.util import immutabledict

NAME = "engine-url"
DESCRIPTION = "Equivalent ways to construct and manipulate engine URLs"
SUBJECT = "URL"
CHECKS = {
    "construction": "has the same typed fields after create and set",
    "query_update": "has the expected query after equivalent updates",
    "query_remove": "removes the same names from any iterable",
    "round_trip": "keeps its components when rendered and parsed",
    "immutability": "is unaffected by later operations or input mutations",
    "equality": "compares and hashes equally across equivalent constructions",
    "raises": "accepts or rejects equivalent inputs consistently",
}

_BLANK_VALUES = "keep_blank_values" in inspect.signature(make_url).parameters
_BLANKS = {"keep_blank_values": True} if _BLANK_VALUES else {}
_DATABASE_QUOTED = tuple(
    int(part)
    for part in sqlalchemy.__version__.split(".")[:2]
    if part.isdigit()
) >= (2, 1)
_TEXT = ("", "a", "b", "a b", "+", "%2F", "é", "x@y", "a&b=c", "?", ":/", "#")
_KEYS = ("a", "b", "c") + _TEXT
_NESTED_INVALID = (
    {"query": {"a": (("b",),)}},
    {"query": {"a": [["b"]]}},
)
_NESTED_CHOICES = (None,) * 12 + _NESTED_INVALID


def init_worker():
    pass


@dataclass
class Scenario:
    fields: dict
    query: dict
    steps: list
    invalid: dict
    nested_invalid: dict = None


@dataclass(frozen=True)
class Model:
    fields: tuple
    query: dict


def scenario(seed):
    rng = random.Random(seed)
    pick = rng.choice

    def value():
        kind = pick((str, str, tuple, list, UserList))
        if kind is str:
            return pick(_TEXT)
        return kind(rng.choices(_TEXT, k=rng.randrange(4)))

    fields = {"drivername": pick(("sqlite", "postgresql", "mysql+pymysql"))}
    if rng.randrange(2):
        fields["username"] = pick(_TEXT)
        if rng.randrange(2):
            fields["password"] = pick(_TEXT)
    if rng.randrange(2):
        fields["host"] = pick(
            ("example.org", "127.0.0.1", "::1", "2001:db8::1")
        )
    if rng.randrange(2):
        fields["database"] = pick(_TEXT + ("/tmp/db",))
    port = pick((None, 0, 5432, "0", "05432", "65535"))
    if port is not None:
        fields["port"] = port

    keys = ("a", "b", pick(_KEYS))
    query = {pick(keys): value() for _ in range(rng.randrange(4))}
    steps = []
    for _ in range(rng.randint(1, 3)):
        pairs = [(pick(keys), value()) for _ in range(rng.randint(1, 4))]
        names = rng.choices(keys + ("missing",), k=rng.randrange(5))
        steps.append((pairs, bool(rng.randrange(2)), names))
    invalid = pick(
        (
            {"port": "bad"},
            {"host": 4},
            {"database": False},
            {"username": 7},
            {"drivername": 3},
            {"query": {"a": 3}},
            {"query": {5: "x"}},
        )
    )
    nested_invalid = pick(_NESTED_CHOICES)
    return Scenario(fields, query, steps, invalid, nested_invalid)


def _value(value):
    return value if isinstance(value, str) else tuple(value)


def _values(value):
    return (value,) if isinstance(value, str) else tuple(value)


def _expected_fields(fields):
    port = fields.get("port")
    if port is not None:
        port = int(port)
    return (
        fields["drivername"],
        fields.get("username"),
        fields.get("password"),
        fields.get("host"),
        port,
        fields.get("database"),
    )


def _expected_query(query):
    return {key: _value(value) for key, value in query.items()}


def _normalized(query):
    return {key: _values(value) for key, value in query.items()}


def _components(fields):
    return tuple((type(value), value) for value in fields)


def _freeze(value):
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple, UserList)):
        return tuple(_freeze(item) for item in value)
    return value


def _snapshot(url):
    return (
        _components(url[:-1]),
        {key: _freeze(value) for key, value in url.query.items()},
        hash(url),
    )


def _merge(query, pairs, append):
    result = dict(query)
    if append:
        for key, value in pairs:
            if key in result:
                result[key] = _values(result[key]) + _values(value)
            else:
                result[key] = _value(value)
        return result
    grouped = {}
    for key, value in pairs:
        if key in grouped:
            grouped[key] = _values(grouped[key]) + _values(value)
        else:
            grouped[key] = _value(value)
    result.update(grouped)
    return result


def _wire(query):
    return all(
        value and (_BLANK_VALUES or "" not in value)
        for value in _normalized(query).values()
    )


def _legacy_database(fields):
    database = fields[5]
    return (
        not _DATABASE_QUOTED
        and database is not None
        and ("@" in database or "?" in database)
    )


def _model_url(model):
    return URL(*model.fields, immutabledict(model.query))


def _run(spec):
    errors = {}

    def diff(check, path, expected, actual):
        if expected != actual:
            errors.setdefault(check, []).append((path, expected, actual))

    def attempt(path, fn, *args, **kw):
        try:
            return fn(*args, **kw)
        except Exception as exc:
            diff("raises", path, "success", (type(exc).__name__, str(exc)))
            return None

    model_fields = _expected_fields(spec.fields)
    model_query = _expected_query(spec.query)
    base_model = Model(model_fields, model_query)
    empty_model = Model(("sqlite", None, None, None, None, None), {})
    try:
        base = _model_url(base_model)
        empty = _model_url(empty_model)
    except Exception as exc:
        return {
            "raises": [
                (
                    "model setup",
                    "success",
                    (type(exc).__name__, str(exc)),
                )
            ]
        }

    saved = []
    mutable = list(spec.query.values())
    mutable_maps = [spec.query]

    def save(path, url):
        state = attempt(path + " snapshot", _snapshot, url)
        if state is not None:
            saved.append((path, url, state))

    def equal(path, expected, actual):
        diff(
            "equality",
            path,
            (True, True, False, False),
            (
                actual == expected,
                expected == actual,
                actual != expected,
                expected != actual,
            ),
        )
        diff("equality", path + " hash", hash(expected), hash(actual))

    def round_trip(path, url, model):
        if not _wire(model.query):
            return
        if _legacy_database(model.fields):
            return
        rendered = url.render_as_string(hide_password=False)
        parsed = make_url(rendered, **_BLANKS)
        diff(
            "round_trip",
            path,
            (_components(model.fields), _normalized(model.query)),
            (_components(parsed[:-1]), _normalized(parsed.query)),
        )

    def check_url(
        check, path, model, got, equality_always=False, save_always=False
    ):
        expected_url = _model_url(model)
        want = (
            _components(model.fields),
            model.query,
            _normalized(model.query),
        )
        actual = (
            _components(got[:-1]),
            dict(got.query),
            _normalized(got.query),
        )
        matched = want == actual
        diff(check, path, want, actual)
        if matched or equality_always:
            attempt(path + " equality", equal, path, expected_url, got)
        if not matched:
            if save_always:
                save(path, got)
            return expected_url
        save(path, got)
        attempt(path + " round trip", round_trip, path, got, model)
        return got

    inputs = dict(spec.fields, query=spec.query)
    create_fields = dict(spec.fields)
    if create_fields.get("port") is not None:
        create_fields["port"] = int(create_fields["port"])
    reversed_query = dict(reversed(model_query.items()))
    mutable_maps.append(reversed_query)
    urls = {
        "create": attempt("create", URL.create, **inputs),
        "set": attempt("set", empty.set, **inputs),
    }
    current = empty
    for name, value in inputs.items():
        current = attempt("set " + name, current.set, **{name: value})
        if current is None:
            break
    urls["incremental"] = current
    urls["reordered"] = attempt(
        "reordered",
        URL.create,
        **create_fields,
        query=reversed_query,
    )
    save("base", base)
    attempt("base round trip", round_trip, "base", base, base_model)
    for path, url in urls.items():
        if url is not None:
            check_url(
                "construction",
                path,
                base_model,
                url,
                equality_always=True,
                save_always=True,
            )

    def call_invalid(fn, *args, **kw):
        try:
            fn(*args, **kw)
        except (TypeError, ValueError) as exc:
            return type(exc).__name__
        except Exception as exc:
            return ("unexpected", type(exc).__name__, str(exc))
        return "accepted"

    invalid_create = call_invalid(URL.create, **dict(inputs, **spec.invalid))
    invalid_set = call_invalid(base.set, **spec.invalid)
    for label, result in (
        ("create", invalid_create),
        ("set", invalid_set),
    ):
        if isinstance(result, tuple):
            diff("raises", "invalid " + label, "TypeError/ValueError", result)
    diff("raises", "invalid consistency", invalid_create, invalid_set)

    if spec.nested_invalid is not None:
        nested = spec.nested_invalid["query"]
        nested_inputs = dict(inputs, query=nested)
        nested_checks = (
            ("create", lambda: URL.create(**nested_inputs)),
            ("set", lambda: base.set(query=nested)),
            ("update_query_dict", lambda: base.update_query_dict(nested)),
            (
                "update_query_pairs",
                lambda: base.update_query_pairs(list(nested.items())),
            ),
        )
        for label, fn in nested_checks:
            result = call_invalid(fn)
            if result not in ("TypeError", "ValueError"):
                diff(
                    "raises",
                    "nested query " + label,
                    "TypeError/ValueError",
                    result,
                )

    query = dict(model_query)
    base = _model_url(Model(model_fields, query))

    for i, (pairs, chosen, names) in enumerate(spec.steps):
        for _key, value in pairs:
            mutable.append(value)
        grouped = _merge({}, pairs, append=False)
        mutable_maps.append(grouped)
        start = base

        def compare_update(path, model, fn, *args, **kw):
            got = attempt(path, fn, *args, **kw)
            if got is None:
                return _model_url(Model(model_fields, model.query))
            return check_url("query_update", path, model, got)

        def compare_string(path, model, string, append):
            got = attempt(
                path,
                start.update_query_string,
                string,
                append=append,
                **_BLANKS,
            )
            if got is None:
                return
            want = (_components(model_fields), _normalized(model.query))
            actual = (_components(got[:-1]), _normalized(got.query))
            diff("query_update", path, want, actual)
            if want == actual:
                save(path, got)
                attempt(
                    path + " round trip",
                    round_trip,
                    path,
                    got,
                    Model(model_fields, model.query),
                )

        next_query = query
        for append in (False, True):
            label = "append" if append else "replace"
            next_model_query = _merge(query, pairs, append)
            step_model = Model(model_fields, next_model_query)
            result = compare_update(
                f"step {i} {label} pairs",
                step_model,
                start.update_query_pairs,
                iter(pairs),
                append=append,
            )
            compare_update(
                f"step {i} {label} dict",
                step_model,
                start.update_query_dict,
                grouped,
                append=append,
            )
            set_query = dict(next_model_query)
            mutable_maps.append(set_query)
            compare_update(
                f"step {i} {label} set",
                step_model,
                start.set,
                query=set_query,
            )
            if _wire(grouped):
                string = urlencode(grouped, doseq=True)
                compare_string(
                    f"step {i} {label} string",
                    step_model,
                    string,
                    append,
                )
            if append == chosen:
                next_query = next_model_query
                base = result

        query = {
            key: value for key, value in next_query.items() if key not in names
        }
        remove_model = Model(model_fields, query)
        collections = (
            ("list", list),
            ("tuple", tuple),
            ("set", set),
            ("iterator", iter),
            ("generator", lambda seq: (key for key in seq)),
        )
        for label, collection in collections:
            path = f"step {i} remove {label}"
            got = attempt(
                path, base.difference_update_query, collection(names)
            )
            if got is None:
                result = _model_url(remove_model)
            else:
                result = check_url("query_remove", path, remove_model, got)
        base = result

    for value in mutable:
        if isinstance(value, (list, UserList)):
            value.append("changed")
    for mapping in mutable_maps:
        mapping["changed_key"] = "changed"
    for path, url, state in saved:
        diff("immutability", path, state, attempt(path, _snapshot, url))
    return errors


def trial(seed):
    try:
        errors = _run(scenario(seed))
    except Exception:
        return seed, "crash", traceback.format_exc(limit=4)
    if errors:
        return seed, "diff", tuple(errors)
    return seed, "ok", None


def replay(seed):
    spec = scenario(seed)
    print(spec)
    try:
        errors = _run(spec)
    except Exception:
        traceback.print_exc()
        return
    for check, differences in errors.items():
        for path, expected, actual in differences:
            print(f"{check} ({path}): expected {expected!r}, got {actual!r}")
    if not errors:
        print("No differences")


def _value_features(value):
    features = {type(value).__name__}
    if isinstance(value, str):
        if value == "":
            features.add("blank query value")
        return features
    if len(value) == 0:
        features.add("empty query sequence")
    elif len(value) == 1:
        features.add("singleton query sequence")
    if any(not isinstance(item, str) for item in value):
        features.add("nested query sequence")
    if any(item == "" for item in value):
        features.add("blank query value")
    return features


def seed_features(seed):
    spec = scenario(seed)
    features = set(spec.fields)
    if isinstance(spec.fields.get("port"), str):
        features.add("string port")
    database = spec.fields.get("database")
    if isinstance(database, str):
        if "?" in database:
            features.add("database ?")
        if "@" in database:
            features.add("database @")
    for value in spec.query.values():
        features.update(_value_features(value))
    for pairs, append, names in spec.steps:
        if len(dict(pairs)) < len(pairs):
            features.add("repeated key")
        for _key, value in pairs:
            features.update(_value_features(value))
        if names:
            features.add("remove")
        if append:
            features.add("append")
    if isinstance(spec.invalid, dict):
        key = next(iter(spec.invalid), None)
        if key is not None:
            features.add("invalid " + key)
    if spec.nested_invalid is not None:
        features.add("invalid nested query")
    return features
