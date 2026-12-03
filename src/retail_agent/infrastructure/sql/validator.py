"""Checks SQL the model wrote itself before it's allowed anywhere near BigQuery.

This is the fallback path (see ADR-002). It's used for questions the semantic
layer can't express, like cohorts or "bought together". The model has more
freedom here, so the checks are stricter and all of them run in code:

1. **One read-only statement.** SELECT or WITH ... SELECT (UNIONs are fine).
   No DML, DDL, scripts or multiple statements.
2. **Known tables only.** The four thelook tables, in our dataset. Not
   INFORMATION_SCHEMA, another dataset or a table function like EXTERNAL_QUERY.
3. **No PII anywhere.** Not selected, not filtered on, not joined on. Neither
   ``SELECT *`` nor turning a whole row into a value (``TO_JSON_STRING(u)``) is
   allowed, since both would carry PII columns along.
4. **No demographics.** Location, age, gender and traffic source go through the
   semantic layer, which hides small groups. Here they're simply refused.
5. **Customer ids can be returned, but only as they are**, so the masker can
   swap them for pseudonyms. There's a short list of safe uses (return it, count
   it, group by it, match it to another customer id) and everything else is
   refused, since there are endless ways to disguise a value in SQL.
6. **No query parameters of its own.** ``@scope_brands`` belongs to us.
7. **Brand scope.** For a manager, every table is swapped for a subquery that
   only holds rows for their brands, so however the SQL is written it can't
   see anything else.

It errs on the safe side. A column called ``email`` is refused whatever table
it's in, for example. A false refusal costs one rephrase, while a leak can't be
undone.
"""

from collections.abc import Callable
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from retail_agent.domain.access import User
from retail_agent.domain.analytics import OutputColumn, QueryParameter, SqlQuery
from retail_agent.domain.privacy import PrivacyPolicy
from retail_agent.shared.errors import PrivacyViolationError, QueryRejectedError

DIALECT = "bigquery"
SCOPE_PARAM = "scope_brands"
CUSTOMER_TABLE = "users"
CUSTOMER_ID = "user_id"

_WRITE_NODES: tuple[type[exp.Expr], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.Command,
    exp.TruncateTable,
)
_READ_ROOTS: tuple[type[exp.Expr], ...] = (exp.Select, exp.SetOperation)
# Aggregates that turn ids into a number. MIN, MAX, ANY_VALUE etc. return an id itself.
_ID_SAFE_AGGREGATES: tuple[type[exp.Expr], ...] = (exp.Count, exp.ApproxDistinct)


def _branches(query: exp.Expr) -> list[exp.Select]:
    """The SELECTs whose rows make up a query: one normally, several for a UNION."""
    query = query.unnest()
    if isinstance(query, exp.SetOperation):
        return [*_branches(query.left), *_branches(query.right)]
    return [query] if isinstance(query, exp.Select) else []


def _is_plain_series(node: exp.Expr) -> bool:
    """A generated list of numbers or dates, like the last 12 months, with no data in it."""
    return isinstance(node, exp.GenerateSeries | exp.GenerateDateArray) and not any(
        node.find_all(exp.Column, exp.Query)
    )


def _value(projection: exp.Expr) -> exp.Expr:
    return projection.this if isinstance(projection, exp.Alias) else projection


def _reject(detail: str, hint: str) -> QueryRejectedError:
    # The detail goes back to the model, so it's written as advice for fixing the query.
    return QueryRejectedError(f"{detail} {hint}".strip())


@dataclass(frozen=True, slots=True)
class _Scope:
    """Which tables appear in the query, by the name or alias they're used under."""

    tables_by_alias: dict[str, str]
    cte_names: frozenset[str]


class FallbackSqlValidator:
    def __init__(self, privacy: PrivacyPolicy, dataset: str, tables: frozenset[str]) -> None:
        project, _, dataset_name = dataset.rpartition(".")
        self._project = project
        self._dataset_name = dataset_name
        self._dataset = dataset
        self._tables = tables
        self._pii_names = frozenset(c.column.lower() for c in privacy.pii)
        self._demographic_names = frozenset(c.column.lower() for c in privacy.aggregate_only)
        self._customer_id_refs = frozenset(
            (c.entity.lower(), c.column.lower()) for c in privacy.pseudonymize
        )

    # --- Entry point ---

    def validate(self, sql: str, *, user: User) -> SqlQuery:
        tree = self._parse_single_select(sql)
        scope = self._check_tables(tree)
        self._check_no_parameters(tree)
        self._check_names_are_unambiguous(tree, scope)
        self._check_columns(tree, scope)
        id_names = self._customer_id_names(tree, scope)
        self._check_id_uses(tree, scope, id_names)
        columns = self._output_columns(tree, scope, id_names)

        parameters: tuple[QueryParameter, ...] = ()
        if not user.scope.unrestricted:
            self._apply_brand_scope(tree, scope)
            brands = tuple(user.scope.sorted_brands())
            parameters = (QueryParameter(SCOPE_PARAM, "STRING", brands, is_array=True),)

        self._qualify_tables(tree, scope)
        return SqlQuery(tree.sql(dialect=DIALECT, pretty=True), parameters, columns)

    # --- 1. One read-only statement ---

    def _parse_single_select(self, sql: str) -> exp.Expr:
        try:
            statements = [s for s in sqlglot.parse(sql, read=DIALECT) if s is not None]
        except ParseError as error:
            raise _reject(f"The SQL couldn't be parsed: {error}", "Check the syntax.") from error
        if len(statements) != 1:
            raise _reject("Only one SQL statement is allowed.", "Combine them with a CTE.")
        tree = statements[0]
        if not isinstance(tree, _READ_ROOTS) or any(tree.find_all(*_WRITE_NODES)):
            raise _reject("Only read-only SELECT queries are allowed.", "")
        return tree

    # --- 2. Known tables only ---

    def _check_tables(self, tree: exp.Expr) -> _Scope:
        cte_names = frozenset(cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE))
        allowed = ", ".join(sorted(self._tables))
        tables_by_alias: dict[str, str] = {}
        for table in tree.find_all(exp.Table):
            name = table.name.lower()
            if not name:
                raise _reject(
                    "Table functions aren't allowed.", f"Query these tables directly: {allowed}."
                )
            is_cte = name in cte_names and not table.db
            if is_cte:
                continue
            if name not in self._tables or not self._in_our_dataset(table):
                raise _reject(
                    f"The table '{table.sql(dialect=DIALECT)}' isn't available.",
                    f"You can only use: {allowed}.",
                )
            tables_by_alias[(table.alias or table.name).lower()] = name
        return _Scope(tables_by_alias, cte_names)

    def _in_our_dataset(self, table: exp.Table) -> bool:
        if table.catalog and table.catalog != self._project:
            return False
        return not table.db or table.db == self._dataset_name

    def _check_names_are_unambiguous(self, tree: exp.Expr, scope: _Scope) -> None:
        """The id checks go by name, so a name has to mean one thing in the whole query."""
        if any(tree.find_all(exp.Pivot)):
            raise _reject("PIVOT and UNPIVOT aren't allowed.", "Use CASE or IF instead.")
        if any(tree.find_all(exp.Struct)):
            raise _reject("STRUCT isn't allowed.", "Select the columns on their own.")
        for unnest in tree.find_all(exp.Unnest):
            if not all(_is_plain_series(e) for e in unnest.expressions):
                raise _reject(
                    "UNNEST only works with GENERATE_ARRAY or GENERATE_DATE_ARRAY.",
                    "Use SELECT ... UNION ALL SELECT ... to list other values.",
                )
        if scope.cte_names & self._tables:
            raise _reject("A CTE can't be called the same as a table.", "Give it a different name.")

        sources: dict[str, set[str]] = {}
        for table in tree.find_all(exp.Table):
            sources.setdefault(table.alias_or_name.lower(), set()).add(table.name.lower())
        for derived in tree.find_all(exp.CTE, exp.Subquery):
            if derived.alias:
                sources.setdefault(derived.alias.lower(), set()).add(f"({derived.alias.lower()})")
            if derived.alias_column_names:
                raise _reject("Column lists after a name aren't allowed.", "Use AS in the SELECT.")
        for alias in scope.tables_by_alias:
            if len(sources[alias]) > 1:
                raise _reject(
                    f"'{alias}' is used for more than one table.", "Give each its own alias."
                )

    # --- 6. No parameters ---

    @staticmethod
    def _check_no_parameters(tree: exp.Expr) -> None:
        if any(tree.find_all(exp.Parameter, exp.Placeholder)):
            raise _reject("Query parameters (@name or ?) aren't allowed.", "Use literal values.")

    # --- 3 and 4. PII, whole rows, demographics ---

    @staticmethod
    def _derived_row_names(tree: exp.Expr, scope: _Scope) -> set[str]:
        """Names that stand for a whole row of a CTE or subquery.

        BigQuery picks the row even when there's a column with the same name.
        """
        names = {q.alias.lower() for q in tree.find_all(exp.Subquery) if q.alias}
        for table in tree.find_all(exp.Table):
            if table.name.lower() in scope.cte_names and not table.db:
                names.add(table.alias_or_name.lower())
        return names

    def _check_columns(self, tree: exp.Expr, scope: _Scope) -> None:
        derived_rows = self._derived_row_names(tree, scope)
        for join in tree.find_all(exp.Join):
            for shared in join.args.get("using") or []:
                if shared.name.lower() in self._pii_names:
                    raise PrivacyViolationError(f"fallback SQL joins on PII column {shared.name}")
        row_names = set(scope.tables_by_alias) | set(scope.tables_by_alias.values())
        for star in tree.find_all(exp.Star):
            if not isinstance(star.parent, exp.Count):
                raise _reject(
                    "SELECT * isn't allowed.", "List the columns you need (COUNT(*) is fine)."
                )
        for column in tree.find_all(exp.Column):
            name = column.name.lower()
            if isinstance(column.this, exp.Star):
                raise _reject("SELECT t.* isn't allowed.", "List the columns you need.")
            if name in self._pii_names:
                raise PrivacyViolationError(f"fallback SQL references PII column {name}")
            if not column.table and name in row_names:
                raise PrivacyViolationError(
                    f"fallback SQL uses the whole row of {name} as a value",
                )
            if not column.table and name in derived_rows:
                raise _reject(
                    f"'{name}' is the name of a subquery, so it means the whole row.",
                    "Put the subquery's name in front of the column, like name.column.",
                )
            if name in self._demographic_names:
                raise _reject(
                    f"'{name}' is a demographic column and can't be used in custom SQL.",
                    "Use query_metrics for breakdowns by location, age, gender or traffic source.",
                )

    # --- 5. Customer ids ---

    def _is_customer_id(self, column: exp.Column, scope: _Scope, id_names: set[str]) -> bool:
        name = column.name.lower()
        table = scope.tables_by_alias.get(column.table.lower()) if column.table else None
        if table is not None:
            # Qualified with a real table, so we know exactly what it is.
            return (table, name) in self._customer_id_refs
        if name in id_names:
            return True
        if column.table:
            return False  # a CTE or subquery column that isn't an id
        # Unqualified: if the query reads the customer table, `id` could be a customer id.
        tables = set(scope.tables_by_alias.values())
        return any((t, name) in self._customer_id_refs for t in tables)

    def _id_positions(self, query: exp.Expr, scope: _Scope, id_names: set[str]) -> set[int]:
        """Which output columns carry customer ids, in any branch of a UNION."""
        return {
            index
            for select in _branches(query)
            for index, projection in enumerate(select.expressions)
            if isinstance(value := _value(projection), exp.Column)
            and self._is_customer_id(value, scope, id_names)
        }

    def _customer_id_names(self, tree: exp.Expr, scope: _Scope) -> set[str]:
        """Every output name that carries a customer id, following aliases through CTEs."""
        names = {CUSTOMER_ID}
        while True:
            found = set(names)
            for query in tree.find_all(exp.Select, exp.SetOperation):
                # A UNION takes its column names from the first branch.
                first = _branches(query)[0].expressions
                for index in self._id_positions(query, scope, names):
                    if index < len(first):
                        found.add(first[index].alias_or_name.lower())
            if found == names:
                return names
            names = found

    def _check_id_uses(self, tree: exp.Expr, scope: _Scope, id_names: set[str]) -> None:
        self._check_id_columns_hold_only_ids(tree, scope, id_names)
        for column in tree.find_all(exp.Column):
            if self._is_customer_id(column, scope, id_names) and not self._id_use_is_safe(
                column, scope, id_names
            ):
                raise _reject(
                    "Customer ids can only be returned as they are or counted.",
                    "You can also group by them or match them to another customer id column. "
                    "Put the table's name in front, like users.id.",
                )

    def _check_id_columns_hold_only_ids(
        self, tree: exp.Expr, scope: _Scope, id_names: set[str]
    ) -> None:
        """Stops a made-up "user_id" from being joined to real ones to find out what they are."""
        reserved = id_names | {column for _, column in self._customer_id_refs}
        for unnest in tree.find_all(exp.Unnest):
            names = {i.name.lower() for i in unnest.find_all(exp.Identifier)}
            if names & reserved:
                raise _reject("A generated list can't be named like an id.", "Rename it.")
        for join in tree.find_all(exp.Join):
            for shared in join.args.get("using") or []:
                # Every real user_id column is a customer id. Other names could match an
                # id to something readable, like USING (id) on products and users.
                if shared.name.lower() in reserved - {CUSTOMER_ID}:
                    raise _reject(f"USING ({shared.name}) isn't allowed.", "Use ON instead.")
        for query in tree.find_all(exp.Select, exp.SetOperation):
            id_positions = self._id_positions(query, scope, id_names)
            for select in _branches(query):
                own = self._id_positions(select, scope, id_names)
                for index, projection in enumerate(select.expressions):
                    named_as_id = projection.alias_or_name.lower() in id_names
                    if index not in own and (index in id_positions or named_as_id):
                        raise _reject(
                            f"'{projection.alias_or_name}' is a customer id in one place and "
                            "something else in another.",
                            "Use a different column name for each.",
                        )

    def _id_use_is_safe(self, column: exp.Column, scope: _Scope, id_names: set[str]) -> bool:
        """True only for the uses we know can't reveal the id. Anything new is refused."""

        def is_id(node: exp.Expr | None) -> bool:
            node = node.unnest() if node is not None else None
            if not isinstance(node, exp.Column) or not self._is_customer_id(node, scope, id_names):
                return False
            # A bare `id` might be anything, so it doesn't count as a match for a real one.
            return bool(node.table) or node.name.lower() in id_names

        node: exp.Expr = column
        while isinstance(node.parent, exp.Paren):
            node = node.parent
        parent = node.parent

        if isinstance(parent, exp.Group | exp.Is):
            return True
        if isinstance(parent, exp.EQ | exp.NEQ):
            return is_id(parent.left) and is_id(parent.right)
        if isinstance(parent, exp.In):
            query = parent.args.get("query")
            return query is not None and 0 in self._id_positions(query, scope, id_names)
        if isinstance(parent, exp.Window):
            return node.arg_key == "partition_by"
        if isinstance(parent, exp.Ordered):
            # Sorting the rows is fine. Ranking by id isn't: the rank gives the id away.
            order = parent.parent
            return order is not None and isinstance(order.parent, exp.Query)

        output = parent if isinstance(parent, exp.Alias) else node
        if isinstance(output.parent, exp.Select) and output.arg_key == "expressions":
            return self._returns_rows(output.parent, is_id)
        return self._is_counted(node)

    @staticmethod
    def _is_counted(node: exp.Expr) -> bool:
        """COUNT(id), COUNT(DISTINCT id) or COUNT(DISTINCT IF(condition, id, NULL))."""
        while (parent := node.parent) is not None:
            if isinstance(parent, _ID_SAFE_AGGREGATES):
                return True
            is_branch = isinstance(parent, exp.If | exp.Case) and node.arg_key != "this"
            if not is_branch and not isinstance(parent, exp.Distinct | exp.Paren):
                return False
            node = parent
        return False

    @staticmethod
    def _returns_rows(select: exp.Expr, is_id: Callable[[exp.Expr | None], bool]) -> bool:
        """False for a subquery used as a value, like ``(SELECT user_id ...) AS x``."""
        node = select
        while isinstance(node.parent, exp.SetOperation | exp.Subquery):
            node = node.parent
        if isinstance(node.parent, exp.In):
            return is_id(node.parent.this)  # only other ids can be looked up in a list of ids
        return node.parent is None or isinstance(
            node.parent, exp.CTE | exp.From | exp.Join | exp.Exists
        )

    def _output_columns(
        self, tree: exp.Expr, scope: _Scope, id_names: set[str]
    ) -> tuple[OutputColumn, ...]:
        id_positions = self._id_positions(tree, scope, id_names)
        return tuple(
            OutputColumn(
                name=projection.alias_or_name,
                source=_value(projection).sql(dialect=DIALECT),
                kind="column",
                pseudonymize=index in id_positions,
            )
            for index, projection in enumerate(_branches(tree)[0].expressions)
        )

    # --- 7. Brand scope ---

    def _scoped_subquery(self, table: str) -> str:
        ds = self._dataset
        in_scope = f"_p.brand IN UNNEST(@{SCOPE_PARAM})"
        items_in_scope = (
            f"SELECT 1 FROM `{ds}.order_items` AS _oi "
            f"JOIN `{ds}.products` AS _p ON _oi.product_id = _p.id WHERE {in_scope}"
        )
        bodies = {
            "products": f"SELECT _p.* FROM `{ds}.products` AS _p WHERE {in_scope}",
            "order_items": (
                f"SELECT _oi.* FROM `{ds}.order_items` AS _oi "
                f"JOIN `{ds}.products` AS _p ON _oi.product_id = _p.id WHERE {in_scope}"
            ),
            # An order or customer is in scope if it has at least one item of their brands.
            "orders": (
                f"SELECT _o.* FROM `{ds}.orders` AS _o "
                f"WHERE EXISTS ({items_in_scope} AND _oi.order_id = _o.order_id)"
            ),
            "users": (
                f"SELECT _u.* FROM `{ds}.users` AS _u "
                f"WHERE EXISTS ({items_in_scope} AND _oi.user_id = _u.id)"
            ),
        }
        if table not in bodies:
            raise _reject(f"No brand scope is defined for '{table}'.", "")
        return f"({bodies[table]})"

    def _apply_brand_scope(self, tree: exp.Expr, scope: _Scope) -> None:
        for table in list(tree.find_all(exp.Table)):
            name = table.name.lower()
            if name in scope.cte_names and not table.db:
                continue
            alias = table.alias or table.name
            subquery = sqlglot.parse_one(self._scoped_subquery(name), read=DIALECT)
            table.replace(
                exp.Subquery(this=subquery, alias=exp.TableAlias(this=exp.to_identifier(alias)))
            )

    def _qualify_tables(self, tree: exp.Expr, scope: _Scope) -> None:
        for table in tree.find_all(exp.Table):
            name = table.name.lower()
            if name in scope.cte_names and not table.db:
                continue
            if not table.alias:
                table.set("alias", exp.TableAlias(this=exp.to_identifier(table.name)))
            table.set("db", exp.to_identifier(self._dataset_name))
            table.set("catalog", exp.to_identifier(self._project, quoted=True))
