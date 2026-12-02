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
   swap them for pseudonyms. Wrapping one in CAST, CONCAT, MIN and so on would
   slip it past the masker, so the only things you can do with an id in the
   output are return it or count it.
6. **No query parameters of its own.** ``@scope_brands`` belongs to us.
7. **Brand scope.** For a manager, every table is swapped for a subquery that
   only holds rows for their brands, so however the SQL is written it can't
   see anything else.

It errs on the safe side. A column called ``email`` is refused whatever table
it's in, for example. A false refusal costs one rephrase, while a leak can't be
undone.
"""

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
        self._check_columns(tree, scope)
        id_names = self._customer_id_names(tree, scope)
        self._check_ids_only_returned_or_counted(tree, scope, id_names)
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

    # --- 6. No parameters ---

    @staticmethod
    def _check_no_parameters(tree: exp.Expr) -> None:
        if any(tree.find_all(exp.Parameter, exp.Placeholder)):
            raise _reject("Query parameters (@name or ?) aren't allowed.", "Use literal values.")

    # --- 3 and 4. PII, whole rows, demographics ---

    def _check_columns(self, tree: exp.Expr, scope: _Scope) -> None:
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

    def _customer_id_names(self, tree: exp.Expr, scope: _Scope) -> set[str]:
        """Every output name that carries a customer id, following aliases through CTEs."""
        names = {CUSTOMER_ID}
        changed = True
        while changed:
            changed = False
            for select in tree.find_all(exp.Select):
                for projection in select.expressions:
                    inner = projection.this if isinstance(projection, exp.Alias) else projection
                    alias = projection.alias_or_name.lower()
                    is_id = isinstance(inner, exp.Column) and self._is_customer_id(
                        inner, scope, names
                    )
                    if is_id and alias not in names:
                        names.add(alias)
                        changed = True
        return names

    def _check_ids_only_returned_or_counted(
        self, tree: exp.Expr, scope: _Scope, id_names: set[str]
    ) -> None:
        for select in tree.find_all(exp.Select):
            for projection in select.expressions:
                inner = projection.this if isinstance(projection, exp.Alias) else projection
                if isinstance(inner, exp.Column):
                    continue
                for column in inner.find_all(exp.Column):
                    if self._is_customer_id(column, scope, id_names) and not self._id_use_is_safe(
                        column, inner
                    ):
                        raise _reject(
                            "Customer ids can only be returned as they are or counted.",
                            "Select the id column on its own, or use COUNT(DISTINCT ...).",
                        )

    @staticmethod
    def _id_use_is_safe(column: exp.Column, root: exp.Expr) -> bool:
        node: exp.Expr | None = column
        while node is not None and node is not root.parent:
            if isinstance(node, _ID_SAFE_AGGREGATES):
                return True
            parent = node.parent
            # Partitioning or ordering a window by id doesn't output it.
            if isinstance(parent, exp.Window) and node is not parent.this:
                return True
            if isinstance(parent, exp.WindowSpec) or isinstance(node, exp.Order):
                return True
            node = parent
        return False

    def _output_columns(
        self, tree: exp.Expr, scope: _Scope, id_names: set[str]
    ) -> tuple[OutputColumn, ...]:
        select = tree
        while isinstance(select, exp.SetOperation):
            select = select.left
        assert isinstance(select, exp.Select)
        columns: list[OutputColumn] = []
        for projection in select.expressions:
            inner = projection.this if isinstance(projection, exp.Alias) else projection
            is_id = isinstance(inner, exp.Column) and self._is_customer_id(inner, scope, id_names)
            columns.append(
                OutputColumn(
                    name=projection.alias_or_name,
                    source=inner.sql(dialect=DIALECT),
                    kind="column",
                    pseudonymize=is_id,
                )
            )
        return tuple(columns)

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
