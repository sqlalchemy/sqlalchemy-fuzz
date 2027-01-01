"""Registry of fuzzers.

A fuzzer is a module providing:

``NAME``, ``DESCRIPTION``
    command name and one-line description

``CHECKS``
    dict of check name -> description, completing the sentence
    "The <SUBJECT> ..."; findings are reported per check

``SUBJECT`` (optional)
    what is generated, as in the sentence above; default ``"statement"``

``MAPPINGS`` (optional)
    names that may appear in brackets after a check name, e.g.
    ``repeat[default]``, in the order they should be reported

``REPORT_PATHS`` (optional)
    report bracketed names as operation paths with example seeds instead
    of a fixed list of mappings

``METRICS`` (optional)
    extra counter names (distinct from the status names). Trials can
    append a fourth item, a dict of counts to sum over the run.

``CASES`` (optional)
    for a fuzzer that enumerates its scenarios, the number of them; seed N
    is case N, and ``--sample`` draws seeds from ``range(CASES)`` rather
    than from the first billion

``init_worker()``
    called once in each worker process before running seeds

``trial(seed)``
    returns ``(seed, status, info)``, where status is ``"ok"``,
    ``"invalid"`` (info is ``(error_class, message)``), ``"diff"`` (info is a
    tuple of failed check names) or ``"crash"`` (info is a traceback)

``seed_features(seed)``
    set of short strings describing what a seed's scenario uses, used to
    group findings

``replay(seed)``
    run a single seed, printing the scenario and any differences

"""

from . import core_cache_key
from . import engine_url
from . import orm_evaluate
from . import orm_loading
from . import orm_strategies
from . import orm_unit_of_work

FUZZERS = {
    fuzzer.NAME: fuzzer
    for fuzzer in (
        orm_loading,
        orm_strategies,
        orm_evaluate,
        core_cache_key,
        engine_url,
        orm_unit_of_work,
    )
}
