"""Собирает русские фразы, которые офис (Python) показывает владельцу: ответы, ошибки, статусы, письма бота. Задания для ИИ, журнал и шаблоны поиска пропускает."""
import ast
import json
import re
import sys
from pathlib import Path

root, out = Path(sys.argv[1]), Path(sys.argv[2])
CY = re.compile(r"[а-яё]{2}", re.I)
SHOW = {"msg", "error", "err", "text", "title", "say", "hint", "note", "name", "label", "why", "what", "desc", "tip", "warn", "sub", "status", "head", "btn", "lead", "about", "pub_note", "answer", "need", "state", "info", "t", "h", "d", "x"}
CALLS = {"_notify", "notify", "send", "edit", "_staff", "RuntimeError", "ValueError", "say", "reply", "_say", "_err", "fail", "toast", "_force_say", "Exception"}
SKIP_CALLS = {"log", "compile", "search", "match", "fullmatch", "sub", "findall", "print", "split", "startswith", "endswith", "replace", "finditer", "strip", "add_argument", "ask", "run_ai"}
res = []


def flat(n):
    if isinstance(n, ast.Constant):
        return n.value if isinstance(n.value, str) else "\1"
    if isinstance(n, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "\1" for v in n.values)
    if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
        return flat(n.left) + flat(n.right)
    return "\1"


def add(f, n, kind):
    for one in [n.body, n.orelse] if isinstance(n, ast.IfExp) else n.values if isinstance(n, ast.BoolOp) else [n]:
        if isinstance(one, (ast.IfExp, ast.BoolOp)):
            add(f, one, kind)
            continue
        if not isinstance(one, (ast.Constant, ast.JoinedStr, ast.BinOp)):
            continue
        s = flat(one)
        if not CY.search(s) or len(s) > 700 or s.count("\n") > 8:
            continue
        for part in re.split(r"\n+|</?(?:b|i|code|a|u|s)\b[^>]*>", s):
            part = re.sub(r"\s+", " ", part).strip()
            i = iter(range(99))
            part = re.sub("\1+", lambda _: "{%d}" % next(i), part)
            if CY.search(part) and re.search(r"[^\W\d_]", part):
                res.append({"f": f, "line": one.lineno, "kind": kind, "s": part})


class V(ast.NodeVisitor):
    def __init__(self, f):
        self.f = f

    def visit_Dict(self, n):
        for k, v in zip(n.keys, n.values):
            if isinstance(k, ast.Constant) and k.value in SHOW:
                add(self.f, v, f"{k.value}:")
        self.generic_visit(n)

    def generic_visit(self, n):
        if isinstance(n, (ast.JoinedStr, ast.Constant)) and "<b>" in flat(n):       # письма бота собираются по частям
            add(self.f, n, "tg")
        if isinstance(n, ast.JoinedStr):                 # куски одной строки отдельно не считаем
            for v in n.values:
                if isinstance(v, ast.FormattedValue):
                    self.visit(v.value)
            return
        super().generic_visit(n)

    def visit_Assign(self, n):
        t = n.targets[0]
        ts, vs = (t.elts, n.value.elts) if isinstance(t, ast.Tuple) and isinstance(n.value, ast.Tuple) and len(t.elts) == len(n.value.elts) else ([t], [n.value])
        for t, v in zip(ts, vs):
            if isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant) and t.slice.value in SHOW:
                add(self.f, v, f"[{t.slice.value}]=")
        self.generic_visit(n)

    def visit_Call(self, n):
        name = getattr(n.func, "attr", getattr(n.func, "id", ""))
        if name in SKIP_CALLS:
            return
        if name in CALLS:
            for a in n.args if (self.f, name) != ("longvid.py", "say") else []:      # там say — это журнал
                add(self.f, a, f"{name}()")
        for k in n.keywords:
            if k.arg in SHOW:
                add(self.f, k.value, f"{k.arg}=")
        self.generic_visit(n)


for p in sorted(root.glob("*.py")):
    if p.name == "license_deploy.py":                    # запускает только автор программы
        continue
    V(p.name).visit(ast.parse(p.read_text(encoding="utf-8")))
news = [e for e in json.loads((root / "changelog.json").read_text(encoding="utf-8")) if e.get("parts") or any(not i.get("dev") for i in e.get("items", []))]
for e in news[-25:]:                                     # страница «Обновления» показывает последние 25 записей
    texts = [e.get("title"), e.get("lead"), e.get("end"), *[i.get("x") for i in e.get("items", []) if not i.get("dev")]]
    for p in e.get("parts", []):
        texts += [p.get("h"), p.get("p"), *p.get("x", [])]
    for s in texts:
        if s and CY.search(s):
            res.append({"f": "changelog.json", "line": 0, "kind": e["id"], "s": re.sub(r"\s+", " ", s).strip()})
out.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
print("фраз офиса:", len(res))
