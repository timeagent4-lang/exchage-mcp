import ast
from pathlib import Path


def test_business_tools_do_not_fetch_raw_ids_directly():
    folder = Path(__file__).resolve().parents[2] / 'ewsmcp' / 'tools'
    offenders = []
    for path in folder.glob('*.py'):
        for node in ast.walk(ast.parse(path.read_text('utf-8'))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == 'fetch':
                    offenders.append((path.name, node.lineno))
    assert not offenders, offenders
