sqlalchemy-fuzz
===============

Differential fuzzers for `SQLAlchemy <https://github.com/sqlalchemy/sqlalchemy>`_.

Each fuzzer generates random scenarios and runs each one several ways that
must give the same result, so no expected result has to be written by
hand.  Any difference is a bug, reported with a seed that replays it.


Fuzzers
-------

``orm-loading``
    Random statements with nested loader options (``selectinload``,
    ``joinedload``, ``subqueryload``, ``immediateload``, ``of_type()``,
    ``relationship.and_()``, ``selectin_polymorphic()``, ``defer`` /
    ``undefer`` / ``load_only``, ``with_expression()``,
    ``with_loader_criteria()``) against plain, ``aliased()`` and
    ``with_polymorphic()`` entities of an inheritance-heavy mapping.
    Checks that each statement loads the same objects:

    * **sibling**: after a statement with the same loader options but a
      different parent statement was cached
    * **repeat**: when run a second time on the same cache, with new
      ``aliased()`` / ``with_polymorphic()`` objects
    * **polymorphic_load**: a statement that works must not raise when a
      subclass sets ``polymorphic_load="selectin"``, which is only a
      loading optimization

    The comparison is against the same statement run with the compiled
    cache disabled, using the loaded object graph (read from each object's
    ``__dict__``, so nothing is lazy loaded) and the number of SQL
    statements emitted.

``orm-evaluate``
    ORM-enabled ``update()`` / ``delete()`` statements with random WHERE
    criteria and SET values: comparisons (column to column, and against
    ``None``), ``and_()`` / ``or_()`` / ``not_()``, ``in_()`` /
    ``not_in()`` (empty, or with ``None`` in the list), ``tuple_().in_()``,
    ``is_()`` / ``is_not()``, ``startswith()`` / ``endswith()``,
    arithmetic including ``/`` and ``%``, string concatenation, and
    constructs the evaluator can't handle, such as ``case()`` and
    ``between()``.  The mapped class has integer, numeric, string, boolean
    and date columns with some NULLs; all rows are loaded into the Session
    first, and some seeds expire attributes or whole objects.  Each
    statement is run with ``synchronize_session`` set to ``"evaluate"``,
    ``"fetch"`` and ``"auto"``, then the objects in the Session are
    compared with the rows in the database.  Checks that the statement:

    * **where**: updates or deletes in the Session the objects whose rows
      its WHERE criteria matched in the database, and no others
    * **values**: leaves the objects it updated with the database's values
    * **raise**: doesn't raise with one ``synchronize_session`` setting but
      not with another.  ``"evaluate"`` raising "Could not evaluate current
      criteria in Python" is documented; such seeds are reported as
      invalid, naming the construct it couldn't evaluate

    The database's semantics are the reference, and this runs against
    SQLite only.  Semantics that differ between backends are out of scope,
    for example Oracle treating ``''`` as NULL, or division by zero (NULL
    on SQLite, an error on PostgreSQL); the generator avoids expressions
    whose result depends on them.  The order in which SQLAlchemy evaluates
    SET values depends on ``PYTHONHASHSEED``, so the workflow sets it to
    ``0``; replay with ``PYTHONHASHSEED=0`` to see the same results.

``core-cache-key``
    Random Core statements: joins and outer joins, subqueries, scalar,
    ``EXISTS`` and ``IN`` subqueries, CTEs (recursive and nesting),
    ``correlate()`` / ``correlate_except()``, ``lateral()``, set
    operations, ``with_only_columns()``, label styles, ``cast()`` /
    ``type_coerce()``, ``literal_column()``, ``text()`` and
    ``TextualSelect``, ``values()``, ``literal_execute`` and expanding
    parameters, ``.params()``, and ``insert()`` / ``update()`` /
    ``delete()`` with ``RETURNING``.  Each statement is built again for
    each use, with new alias, subquery and ``table()`` objects, alongside
    a variant with only literal values changed and variants with one
    structural change each.  Checks that the statement:

    * **collision**: compiles the same as each variant that has the same
      cache key: SQL, result columns, parameter types and
      ``literal_execute`` parameters, on the SQLite, PostgreSQL, MySQL and
      SQL Server dialects
    * **anon_labels**: also numbers its anonymous labels, which become
      result keys, the same as those variants
    * **literal_key**: has the same cache key as the variant with only
      literal values changed
    * **params**: gets the same parameters from the compiled form of an
      equal-key statement, as the compiled cache gives it, as when it's
      compiled on its own
    * **execution**: returns the same rows on SQLite (and for DML leaves
      the same table contents) when run after its variants on the same
      cache as with the compiled cache disabled

    A cache key that changes for a structural change while the SQL stays
    the same is only a missed cache hit, and isn't reported.  Anonymous
    parameter names, which aren't part of the cache key, are compared by
    position.

``orm-unit-of-work``
    Random sequences of session operations (add, delete, attribute
    changes, many-to-one and collection changes, moving children between
    parents, orphans, ``merge()``, ``expire()`` / ``refresh()``,
    ``expunge()``, ``commit()``, ``begin_nested()`` released or rolled
    back) against a mapping with cascades, ``post_update``, a
    self-referential tree, many-to-many (one of them self-referential),
    and joined and single table inheritance.  Each sequence is run
    flushing after every operation (``flush_each``), flushing only where
    needed (``flush_end``), and as ``flush_end`` without insertmanyvalues.
    Checks that the sequence:

    * **flush_timing**: leaves the same rows in ``flush_each`` and
      ``flush_end``, and raises in both or neither
    * **persisted**: after the final flush, leaves objects in the session
      that match the rows
    * **rollback**: after a SAVEPOINT rollback, leaves objects in the
      session that match the rows, for the attributes that the
      documentation says a rollback keeps
    * **batching**: leaves the same rows with and without
      ``use_insertmanyvalues``

    Rows are read with plain SQL and compared by a ``tag`` column holding
    each object's logical id, not by autoincrement primary key.  SQLite
    enforces foreign keys, so statements emitted in an order the foreign
    keys don't allow fail.

    The generator avoids sequences that run into known or documented
    limits of the unit of work, which would otherwise fail every week:
    deleting a row and inserting one with the same primary key or unique
    value in one flush (the "DELETE before INSERT" problem, `#2501
    <https://github.com/sqlalchemy/sqlalchemy/issues/2501>`_; there are no
    unique constraints, and SQLite never reuses an autoincrement key),
    making a node the child of one of its former descendants in one flush
    without ``post_update`` (`#1063
    <https://github.com/sqlalchemy/sqlalchemy/issues/1063>`_), deleting
    an object that a reference made since the last flush still points to,
    deleting pending objects, and flushing pending orphans.  The module
    docstring has the full list.

``orm-strategies``
    Random statements whose shape makes eager loading rewrite the query
    (``LIMIT`` / ``OFFSET``, ``DISTINCT``, joining and filtering along a
    relationship that is also eagerly loaded, ``ORDER BY`` on a related
    column) against plain, ``aliased()`` and ``with_polymorphic()``
    entities of a mapping with relationships into and out of an
    inheritance hierarchy, a many-to-many and a self-referential tree.
    Checks that each statement loads the same objects whichever loader
    strategy each relationship uses:

    * **mapping**: with relationships configured ``lazy="joined"``,
      ``"selectin"``, ``"subquery"``, ``"immediate"`` or a mix, with
      ``join_depth`` on the self-referential ones
    * **options**: with a random tree of loader options (``joinedload``,
      ``selectinload``, ``subqueryload``, ``immediateload``, ``lazyload``,
      ``defaultload``, ``of_type()``, ``relationship.and_()``, ``defer`` /
      ``undefer`` / ``load_only``)
    * **raises**: a statement that works with lazy loading must not raise
      with other strategies
    * **loops**: nor load in an endless loop

    The comparison is against the same statement with everything lazy
    loaded, using the object graph after accessing every attribute to a
    fixed depth, lazy loading whatever wasn't loaded: the identities,
    column values and related objects of each object, in order where the
    relationship has ``order_by``.  SQL statement counts aren't compared,
    as they legitimately differ between strategies.

``engine-url``
    Engine URL construction, query manipulation and render/parse round
    trips.  Each seed generates driver, optional credentials, host, port
    (integer, zero, or numeric strings including a leading zero), database
    and a query mapping whose values are scalars or tuples, lists and
    ``UserList`` sequences, including empty and singleton sequences.  One
    to three steps replace or append query pairs, update by dict, ``set()``
    or query string, and remove repeated names from lists, tuples, sets,
    iterators and generators.  Before each step the fuzzer sets or clears
    a field, copies the URL or round trips it through pickle.  These extra
    choices are drawn last to preserve earlier seeds' inputs.
    Expected fields and queries are modeled as
    plain tuples and dicts, never taken from ``URL.create()`` or another
    operation under test, and each check starts from the model.  Checks
    that the URL:

    * **construction**: has the same typed fields and query after
      ``URL.create()``, single and incremental ``set()``, and a reordered
      query dict
    * **query_update**: has the expected query after equivalent pair,
      dict, ``set()`` and query-string updates, replacing or appending
    * **query_remove**: removes the same names from any iterable
    * **round_trip**: keeps its components when rendered with
      ``render_as_string(hide_password=False)`` and parsed with
      ``make_url()``
    * **immutability**: is unaffected by later operations, by mutating
      input query lists and mappings after construction/updates, and by
      changes to earlier results
    * **equality**: compares and hashes equally across equivalent
      constructions
    * **distinct**: distinguishes single-component changes with equality,
      inequality, set membership and dictionary lookup
    * **normalized**: exposes the modeled sequences in ``normalized_query``
    * **copies**: retains its fields and query through shallow and deep
      copies and pickling
    * **state**: retains the expected state across interleaved field and
      query changes, including clearing fields with ``_replace()``
    * **translation**: translates non-false fields to connection arguments
      under default and alternate names
    * **raises**: rejects each invalid input independently, even if all
      entry points agree.  Includes explicitly nested query sequences
      at creation, replacement and update (`#13889
      <https://github.com/sqlalchemy/sqlalchemy/issues/13889>`_)

    Query strings cannot distinguish a scalar from a singleton sequence or
    express a zero-length sequence.  Wire checks normalize singletons and
    drop empty sequences.  They retain blanks with ``keep_blank_values``
    where available (`#13697
    <https://github.com/sqlalchemy/sqlalchemy/issues/13697>`_) and model
    their loss otherwise.  For query-string updates the model drops
    unrepresented values before merging.  On 2.0 only, project out a
    database containing ``@`` or ``?`` before rendering (`#11234
    <https://github.com/sqlalchemy/sqlalchemy/issues/11234>`_), still
    checking every other field.

    The report counts round-trip attempts, not seeds: projected if the
    database was removed, otherwise lossy if query values were dropped,
    otherwise full.  Each failing check lists the number of distinct
    seeds and an example replay command for each failing operation.


Bugs found
----------

``orm-loading``:

* `#13777 <https://github.com/sqlalchemy/sqlalchemy/issues/13777>`_ -
  loader options under ``selectin_polymorphic()`` skipped depending on
  what was cached before (found by hand; the reason this fuzzer exists)
* `#13779 <https://github.com/sqlalchemy/sqlalchemy/issues/13779>`_ -
  options nested under ``subqueryload()`` of an aliased entity ignored once
  the statement is cached
* `#13780 <https://github.com/sqlalchemy/sqlalchemy/issues/13780>`_ -
  ``polymorphic_load="selectin"`` raises for loader options against an
  ``aliased()`` base entity

How this repo came about: `#1 <https://github.com/sqlalchemy/sqlalchemy-fuzz/issues/1>`_.


Why this runs every week
------------------------

Each bug found gets a regression test in SQLAlchemy, but a regression test
pins down one statement.  The bugs found so far live in how loader options
are matched up with cached statements, paths and aliased entities, which
can break for any of thousands of combinations of options and entities.
#13777 is an example: its test covers ``selectin_polymorphic()``, while
the fuzzer also reaches the same code through ``polymorphic_load="selectin"``,
which no test covers specifically.  A change to option and path handling,
cache key generation or a loader strategy could break a combination that
no test covers, and nothing else would notice.

So the `Fuzz workflow <.github/workflows/fuzz.yaml>`_ runs every Monday
against SQLAlchemy ``main`` and ``rel_2_0``, and does two things in each
run:

* Runs a fixed range of seeds, ``0:20000``.  The result only changes when
  SQLAlchemy or the fuzzer changes, so a failure after a green run means
  something merged that week broke loading.
* Runs 20000 more seeds, sampled at random from the first billion and
  distinct from the fixed range, to keep looking for bugs that the fixed
  range has not reached.  Each check in the report says how many of its
  failing seeds are in the fixed range; a check failing only on sampled
  seeds is more likely an existing bug than a new one.  The sampling is
  seeded with the run id, so ``main`` and ``rel_2_0`` get the same seeds,
  and the report gives the command that runs them again.
* Runs the seeds named in the open fuzz issues (below) again.  Most
  findings come from sampled seeds, which the next run won't sample
  again, so without this a check would look fixed just because nothing
  tried the seeds that found it.

The weekly run files what it finds as issues in this repo, one per fuzzer
and check, and keeps them up to date:

* a check that keeps failing gets a comment on its open issue each week,
  not a new issue
* once a finding is triaged, the SQLAlchemy issue it led to is linked
  from the fuzz issue, as ``sqlalchemy/sqlalchemy#NNNN`` in a comment, or
  by mentioning the fuzz issue from the SQLAlchemy issue
* when the check passes on every branch tested, including on every seed
  named in the fuzz issue, and every linked SQLAlchemy issue is closed,
  the run closes the fuzz issue; while a
  linked issue is still open, it labels the fuzz issue ``fuzz-passing``
  and waits
* if the check fails again later, a new issue is opened that links to the
  closed one

So fixing the SQLAlchemy issue is enough; the fuzz issue closes itself on
the next weekly run.

A push to ``main`` that changes the fuzzers runs the same seeds, without
filing issues, so a new or changed fuzzer gets a run right away.

It can also be run by hand from the Actions tab, or with::

    gh workflow run fuzz.yaml -R sqlalchemy/sqlalchemy-fuzz \
        -f seeds=0:20000 -f sample=20000 -f refs='["main"]'

``-f sample_seed=N`` repeats an earlier run's sampled seeds.


Running locally
---------------

The fuzzers test whichever SQLAlchemy is importable, so install a
SQLAlchemy checkout and this repo into the same virtualenv.  SQLAlchemy is
deliberately not a dependency, so that pip won't replace the checkout with
a release::

    python -m venv .venv
    .venv/bin/pip install /path/to/sqlalchemy   # or pip install -e
    .venv/bin/pip install -e .

    .venv/bin/sqla-fuzz orm-loading --seeds 0:20000

``--sample N`` also runs N seeds sampled from outside that range, as the
workflow does; the report shows the ``--sample-seed`` that runs the same
ones again.  ``--retry SEED,...`` also runs the seeds given, as the
workflow does with the seeds of the open fuzz issues, which
``sqla-fuzz-issues --open-seeds FUZZER`` prints.  ``--procs`` sets the number of worker processes (default: one per CPU);
20000 seeds take a few seconds on 8 cores.  The exit status is 1 if
anything was found.  ``--markdown FILE`` appends the report to a file,
which the workflow uses for the run summary.

To look at a single finding::

    .venv/bin/sqla-fuzz orm-loading --replay 35

which prints the generated scenario and every difference, for example::

    ('Paperwork', 1).person_id: expected '<unloaded>', got 1

A seed always generates the same scenario for a given version of this
repo, so a seed from a report replays against the same commit of
sqlalchemy-fuzz; the report header names it.


Reading the report
------------------

The first lines name the SQLAlchemy commit tested and count the seeds:
those *with differences*, those *OK*, and those *skipped as invalid*,
where the generated scenario raises regardless (for example, two loader
options that conflict on the same path); the most common such errors are
listed at the end.

Then there is a section per check that failed, listing how many seeds
failed it.  A seed failing more than one check is listed under each.  A
section lists which features every failing seed has in common, which is
the best clue to the cause, the most frequent features, and the smallest
seeds with a replay command.  Many seeds are usually the same bug reached
in different ways; the number of seeds says how easy a bug is to hit, not
how many bugs there are.


Adding a fuzzer
---------------

Add a module to ``src/sqlalchemy_fuzz/fuzzers/`` and register it in
``fuzzers/__init__.py``, whose docstring describes what a fuzzer module
provides.  It gets a ``sqla-fuzz <name>`` command, and is added to the
workflow by adding its name to the ``fuzzer`` matrix in
``.github/workflows/fuzz.yaml``.
