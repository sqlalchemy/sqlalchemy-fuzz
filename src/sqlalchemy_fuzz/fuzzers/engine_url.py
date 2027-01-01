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
normalized values after dropping empty sequences and, on 2.0, blanks.
On 2.0, which does not quote the database portion (#11234), project out
only an unrepresentable database containing ``@`` or ``?``. Count full,
lossy and projected round trips separately.
Never use real connection details or load a dialect.
"""

from collections import Counter
from collections import UserList
import copy
from dataclasses import dataclass
import inspect
import pickle
import random
import re
import traceback
from urllib.parse import urlencode

import sqlalchemy
from sqlalchemy.engine import make_url
from sqlalchemy.engine import URL
from sqlalchemy.util import immutabledict

NAME = "engine-url"
DESCRIPTION = "Equivalent ways to construct and manipulate engine URLs"
SUBJECT = "URL"
REPORT_PATHS = True
METRICS = ("full round trips", "lossy round trips", "projected round trips")
CHECKS = {
    "normalized": "exposes the expected sequences in normalized_query",
    "distinct": "distinguishes URLs differing in one component",
    "copies": "preserves its state through copying and pickling",
    "translation": "translates connection arguments as documented",
    "state": "preserves modeled fields across successive changes",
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
    changes: tuple = ()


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
    # Draw after all legacy inputs so existing seeds remain replayable.
    changes = tuple(
        (pick(("set", "clear", "copy", "pickle")), pick(_FIELDS[1:]))
        for _ in steps
    )
    return Scenario(fields, query, steps, invalid, nested_invalid, changes)


def _value(value):
    return value if isinstance(value, str) else tuple(value)


def _values(value):
    return (value,) if isinstance(value, str) else tuple(value)


_FIELDS = ("drivername", "username", "password", "host", "port", "database")
_ALTERNATES = ("other", "name", "value", "db.example.org", 1234, "db")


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
    result = {}
    for key, values in _normalized(query).items():
        kept = tuple(v for v in values if v or _BLANK_VALUES)
        if kept:
            result[key] = kept
    return result


def _pickle_copy(url):
    return pickle.loads(pickle.dumps(url))


def _legacy_database(fields):
    database = fields[5]
    return (
        not _DATABASE_QUOTED
        and database is not None
        and ("@" in database or "?" in database)
    )


def _model_url(model):
    return URL(*model.fields, immutabledict(model.query))


def _run(spec, counts):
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

    def equal(path, expected, actual, same=True):
        check = "equality" if same else "distinct"
        diff(
            check,
            path,
            (same, same, not same, not same, same, same),
            (
                actual == expected,
                expected == actual,
                actual != expected,
                expected != actual,
                actual in {expected},
                {expected: True}.get(actual, False),
            ),
        )
        if same:
            diff(check, path + " hash", hash(expected), hash(actual))

    def round_trip(path, url, model):
        fields = model.fields
        wire = _wire(model.query)
        if _legacy_database(fields):
            fields = fields[:-1] + (None,)
            url = url._replace(database=None)
            counts["projected round trips"] += 1
        elif wire != _normalized(model.query):
            counts["lossy round trips"] += 1
        else:
            counts["full round trips"] += 1
        rendered = url.render_as_string(hide_password=False)
        parsed = make_url(rendered, **_BLANKS)
        diff(
            "round_trip",
            path,
            (_components(fields), wire),
            (_components(parsed[:-1]), _normalized(parsed.query)),
        )

    def check_normalized(path, url, expected):
        actual = attempt(path + " normalized", lambda: url.normalized_query)
        diff("normalized", path, expected, actual)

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
        if matched:
            check_normalized(path, got, want[2])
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

    def check_extras(url, model):
        fields = dict(zip(_FIELDS, model.fields))
        for names in ({}, {"username": "user", "database": "dbname"}):
            expected = {
                names.get(k, k): v
                for k, v in fields.items()
                if k != "drivername" and v
            }
            diff(
                "translation",
                "renamed" if names else "default",
                expected,
                url.translate_connect_args(**names),
            )
        for key, value in zip(_FIELDS, _ALTERNATES):
            other = url._replace(**{key: value})
            equal(key, url, other, False)
        other = url.set(query=dict(model.query, changed="yes"))
        equal("query", url, other, False)
        for fn in (copy.copy, copy.deepcopy, _pickle_copy):
            got = attempt(fn.__name__, fn, url)
            if got is not None:
                check_url("copies", fn.__name__, model, got)

    attempt("extras", check_extras, base, base_model)

    def check_invalid(label, invalid):
        def reject(fn, *args, **kw):
            try:
                fn(*args, **kw)
            except (TypeError, ValueError) as exc:
                return type(exc).__name__
            except Exception as exc:
                result = (type(exc).__name__, str(exc))
            else:
                result = "accepted"
            diff("raises", label + " " + fn.__name__, "rejection", result)
            return result

        create = reject(URL.create, **dict(inputs, **invalid))
        replace = reject(base.set, **invalid)
        diff("raises", label + " consistency", create, replace)
        if "query" in invalid:
            reject(base.update_query_dict, invalid["query"])
            reject(base.update_query_pairs, list(invalid["query"].items()))

    check_invalid("invalid " + next(iter(spec.invalid)), spec.invalid)
    if spec.nested_invalid is not None:
        check_invalid("nested query", spec.nested_invalid)

    query = dict(model_query)
    base = _model_url(Model(model_fields, query))

    for i, (pairs, chosen, names) in enumerate(spec.steps):
        for _key, value in pairs:
            mutable.append(value)
        grouped = _merge({}, pairs, append=False)
        mutable_maps.append(grouped)
        if spec.changes:
            op, key = spec.changes[i]
            path = f"step {i} {op}"
            fields = dict(zip(_FIELDS, model_fields))
            if op in ("set", "clear"):
                path += " " + key
                changes = {key: None}
                if op == "set":
                    changes[key] = _ALTERNATES[_FIELDS.index(key)]
                    if key == "password" and fields["username"] is None:
                        changes["username"] = "name"
                    fn = base.set
                else:
                    if key == "username":
                        changes["password"] = None
                    fn = base._replace
                fields.update(changes)
                got = attempt(path, fn, **changes)
            else:
                fn = copy.copy if op == "copy" else _pickle_copy
                got = attempt(path, fn, base)
            updated = _expected_fields(fields)
            model = Model(updated, query)
            if got is None:
                base = _model_url(model)
            else:
                if updated != model_fields:
                    attempt(path, equal, path, base, got, False)
                base = check_url("state", path, model, got)
            model_fields = updated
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
                check_normalized(path, got, want[1])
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
            # Drop unrepresented values *before* merging: a missing
            # replacement key leaves the original value untouched.
            wire_query = _merge(query, _wire(grouped).items(), append)
            compare_string(
                f"step {i} {label} string",
                Model(model_fields, wire_query),
                urlencode(grouped, doseq=True),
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
        counts = Counter()
        errors = _run(scenario(seed), counts)
    except Exception:
        return seed, "crash", traceback.format_exc(limit=4)
    if errors:
        kinds = {
            f"{check}[{re.sub(r'step [0-9]+ ', '', path)}]"
            for check, diffs in errors.items()
            for path, _, _ in diffs
        }
        return seed, "diff", tuple(sorted(kinds)), counts
    return seed, "ok", None, counts


def replay(seed):
    spec = scenario(seed)
    print(spec)
    try:
        counts = Counter()
        errors = _run(spec, counts)
        print("Round trips:", dict(counts))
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
    for op, key in spec.changes:
        features.add(f"{op} {key}" if op in ("set", "clear") else op)
    if isinstance(spec.invalid, dict):
        key = next(iter(spec.invalid), None)
        if key is not None:
            features.add("invalid " + key)
    if spec.nested_invalid is not None:
        features.add("invalid nested query")
    return features
