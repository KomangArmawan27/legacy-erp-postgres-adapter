import ast
from typing import Any

from app.shared.expr.functions import HELPER_FUNCS, MATH_FUNCS


def evaluate_expression(expr: str, context: dict[str, Any], *, raise_on_error: bool = False) -> Any:
    if not expr or not expr.strip():
        return None
    expr_str = expr.strip()

    ctx = {k.lower(): v for k, v in context.items()}

    if expr_str.lower() in ctx:
        return ctx[expr_str.lower()]

    try:
        return float(expr_str) if "." in expr_str else int(expr_str)
    except ValueError:
        pass

    if (expr_str.startswith("'") and expr_str.endswith("'")) or (
        expr_str.startswith('"') and expr_str.endswith('"')
    ):
        return expr_str[1:-1]

    class SafeEvaluator(ast.NodeVisitor):
        def visit(self, node):
            if isinstance(node, ast.Expression):
                return self.visit(node.body)
            if isinstance(node, ast.Constant):
                return node.value
            if isinstance(node, ast.Name):
                name_lower = node.id.lower()
                if name_lower in ctx:
                    return ctx[name_lower]
                if name_lower in HELPER_FUNCS:
                    return HELPER_FUNCS[name_lower]
                if node.id == "Math":
                    return "MathNamespace"
                raise ValueError(f"Unknown variable: {node.id}")
            if isinstance(node, ast.Attribute):
                value = self.visit(node.value)
                if value == "MathNamespace" and node.attr.lower() in MATH_FUNCS:
                    return MATH_FUNCS[node.attr.lower()]
                raise AttributeError(f"Invalid attribute: {node.attr}")
            if isinstance(node, ast.BinOp):
                left = self.visit(node.left)
                right = self.visit(node.right)
                if isinstance(node.op, ast.Add):
                    return left + right
                if isinstance(node.op, ast.Sub):
                    return left - right
                if isinstance(node.op, ast.Mult):
                    return left * right
                if isinstance(node.op, ast.Div):
                    return left / right if right != 0 else 0
                if isinstance(node.op, ast.Mod):
                    return left % right
                raise ValueError("Unsupported operator")
            if isinstance(node, ast.UnaryOp):
                operand = self.visit(node.operand)
                if isinstance(node.op, ast.USub):
                    return -operand
                if isinstance(node.op, ast.UAdd):
                    return +operand
                if isinstance(node.op, ast.Not):
                    return not operand
                raise ValueError("Unsupported unary operator")
            if isinstance(node, ast.BoolOp):
                if isinstance(node.op, ast.And):
                    result = True
                    for v in node.values:
                        result = self.visit(v)
                        if not result:
                            return result
                    return result
                if isinstance(node.op, ast.Or):
                    result = False
                    for v in node.values:
                        result = self.visit(v)
                        if result:
                            return result
                    return result
                raise ValueError("Unsupported boolean operator")
            if isinstance(node, ast.IfExp):
                test = self.visit(node.test)
                return self.visit(node.body) if test else self.visit(node.orelse)
            if isinstance(node, ast.Compare):
                left = self.visit(node.left)
                for op, comp in zip(node.ops, node.comparators, strict=False):
                    right = self.visit(comp)
                    if isinstance(op, ast.Eq) and left != right:
                        return False
                    if isinstance(op, ast.NotEq) and left == right:
                        return False
                    if isinstance(op, ast.Lt) and not (left < right):
                        return False
                    if isinstance(op, ast.LtE) and not (left <= right):
                        return False
                    if isinstance(op, ast.Gt) and not (left > right):
                        return False
                    if isinstance(op, ast.GtE) and not (left >= right):
                        return False
                    left = right
                return True
            if isinstance(node, ast.Call):
                func = self.visit(node.func)
                args = [self.visit(arg) for arg in node.args]
                if callable(func):
                    return func(*args)
                raise ValueError("Unsupported function call")
            raise TypeError(f"Unsupported expression construct: {type(node).__name__}")

    try:
        tree = ast.parse(expr_str, mode="eval")
        evaluator = SafeEvaluator()
        return evaluator.visit(tree)
    except Exception:
        if raise_on_error:
            raise
        return None
