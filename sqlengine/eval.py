"""Expression evaluation and type coercion."""

from __future__ import annotations

from typing import Any, Mapping, Optional

from . import ast_nodes as ast
from .errors import ColumnNotFoundError, SqlError, TypeMismatchError

_COMPARISON_OPS = {"=", "!=", "<", "<=", ">", ">="}
_ARITH_OPS = {"+", "-", "*", "/"}

# A row context maps lower-case column name -> value.
RowContext = Mapping[str, Any]


def truthy(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, (bool, int, float)):
        return value != 0
    return bool(value)


def coerce(value: Any, expected_type: str, column: str = "<value>") -> Any:
    """Coerce *value* to the physical type of a column."""
    if expected_type in {"ANY", ""}:
        return value
    if value is None:
        return None
    if expected_type in {"INT", "INTEGER"}:
        if isinstance(value, bool):
            raise TypeMismatchError(f"Column {column!r} expects INT, got BOOL {value!r}")
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        raise TypeMismatchError(f"Column {column!r} expects INT, got {value!r}")
    if expected_type in {"REAL", "FLOAT"}:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeMismatchError(f"Column {column!r} expects REAL, got {value!r}")
        return float(value)
    if expected_type in {"TEXT", "STRING"}:
        if not isinstance(value, str):
            raise TypeMismatchError(f"Column {column!r} expects TEXT, got {value!r}")
        return value
    if expected_type in {"BOOL", "BOOLEAN"}:
        if not isinstance(value, bool):
            raise TypeMismatchError(f"Column {column!r} expects BOOL, got {value!r}")
        return value
    raise TypeMismatchError(f"Unknown column type {expected_type!r}")


def eval_expr(
    expr: ast.Expr,
    columns: RowContext,
    qualifier: Optional[str] = None,
) -> Any:
    """Evaluate *expr* against a row.

    ``columns`` maps lower-case column names to values.  ``qualifier`` is the
    table alias / name that unqualified and qualified column references must
    agree with; a qualifier that names some other relation is an error rather
    than a silent lookup miss.
    """
    if isinstance(expr, ast.Literal):
        return expr.value
    if isinstance(expr, ast.ColumnRef):
        if expr.qualifier is not None and (
            qualifier is None or expr.qualifier.upper() != qualifier.upper()
        ):
            raise ColumnNotFoundError(
                f"Unknown table qualifier {expr.qualifier!r} in expression"
            )
        key = expr.column.lower()
        if key not in columns:
            raise ColumnNotFoundError(f"No such column {expr.column!r}")
        return columns[key]
    if isinstance(expr, ast.UnaryOp):
        value = eval_expr(expr.operand, columns, qualifier)
        if expr.op == "NOT":
            return None if value is None else not truthy(value)
        if value is None:
            return None
        _require_number(value, expr.op)
        return -value if expr.op == "-" else value
    if isinstance(expr, ast.IsNull):
        value = eval_expr(expr.operand, columns, qualifier)
        result = value is None
        return not result if expr.negated else result
    if isinstance(expr, ast.BinaryOp):
        op = expr.op.upper()
        if op in {"AND", "OR"}:
            return _eval_logic(expr, columns, qualifier, op)
        left = eval_expr(expr.left, columns, qualifier)
        right = eval_expr(expr.right, columns, qualifier)
        if op in _COMPARISON_OPS:
            if left is None or right is None:
                return None
            _check_comparable(left, right)
            return {
                "=": left == right,
                "!=": left != right,
                "<": left < right,
                "<=": left <= right,
                ">": left > right,
                ">=": left >= right,
            }[op]
        if op in _ARITH_OPS:
            if left is None or right is None:
                return None
            _require_number(left, op)
            _require_number(right, op)
            if op == "+":
                return left + right
            if op == "-":
                return left - right
            if op == "*":
                return left * right
            if right == 0:
                raise SqlError("Division by zero")
            return left / right
    raise SqlError(f"Unsupported expression operator {getattr(expr, 'op', expr)!r}")


def _eval_logic(
    expr: ast.BinaryOp, columns: RowContext, qualifier: Optional[str], op: str
) -> Any:
    left = eval_expr(expr.left, columns, qualifier)
    if op == "AND" and left is not None and not truthy(left):
        return False
    if op == "OR" and left is not None and truthy(left):
        return True
    right = eval_expr(expr.right, columns, qualifier)
    if op == "AND":
        if right is not None and not truthy(right):
            return False
        return None if (left is None or right is None) else True
    if right is not None and truthy(right):
        return True
    return None if (left is None or right is None) else False


def _require_number(value: Any, op: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeMismatchError(f"Operator {op!r} requires a number, got {value!r}")


def _check_comparable(left: Any, right: Any) -> None:
    if isinstance(left, bool) or isinstance(right, bool):
        if not (isinstance(left, bool) and isinstance(right, bool)):
            raise TypeMismatchError(f"Cannot compare {left!r} with {right!r}")
        return
    numeric = (int, float)
    if isinstance(left, numeric) and isinstance(right, numeric):
        return
    if isinstance(left, str) and isinstance(right, str):
        return
    raise TypeMismatchError(f"Cannot compare {left!r} with {right!r}")


def sort_key(value: Any) -> tuple:
    """A total sort key; NULLs sort first, then numbers, then strings."""
    if value is None:
        return (0, 0.0, "")
    if isinstance(value, bool):
        return (1, float(value), "")
    if isinstance(value, (int, float)):
        return (1, float(value), "")
    return (2, 0.0, str(value))
