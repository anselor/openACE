import ast
import pathlib


ROOT = pathlib.Path(__file__).resolve().parents[2]


def parse(path, source=None):
    path = pathlib.Path(path)
    return ast.parse(path.read_text() if source is None else source, str(path))


def enclosing_functions(tree):
    """Yield nodes with stable class/function context without relying on line numbers."""
    out = []

    class Visitor(ast.NodeVisitor):
        def __init__(self):
            self.classes = []

        def visit_ClassDef(self, node):
            self.classes.append(node.name)
            self.generic_visit(node)
            self.classes.pop()

        def visit_FunctionDef(self, node):
            out.append((self.classes[-1] if self.classes else "", node.name, node))
            # Nested functions get their own context as well as appearing in the outer walk. That is
            # intentional: a new closure is a new dependency site.
            self.generic_visit(node)

        visit_AsyncFunctionDef = visit_FunctionDef

    Visitor().visit(tree)
    return out
