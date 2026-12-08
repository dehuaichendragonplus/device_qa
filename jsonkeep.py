"""保留原文件格式地写回 JSON：只改动变化的部分，让 git diff 只出真正改了的行。

dumps_like(original_text, new_obj)：
  - 解析原文，记下每个值在原文里的位置；
  - 值没变（深比较相等）→ 原文片段原样照抄（缩进、单行 / 多行写法、键顺序都不动）；
  - 对象 / 数组变了 → 按它原来的风格输出：原来写在一行的仍写一行，原来多行的按原缩进逐项展开、逐项递归；
  - 数组里的元素按 id（对象带 id 时）或位置找原来的对应项；新增的元素跟随同数组其他元素的风格（单行或多行）；
  - 结果必须解析回与 new_obj 相等，否则抛 ValueError（调用方回退到标准格式）。
"""
import json

_DEC = json.JSONDecoder()
_WS = " \t\n\r"


class _Node:
    __slots__ = ("value", "start", "end", "keys", "items")

    def __init__(self, value, start, end, keys=None, items=None):
        self.value, self.start, self.end, self.keys, self.items = value, start, end, keys, items


def _ws(s, i):
    while i < len(s) and s[i] in _WS:
        i += 1
    return i


def _parse(s, i):
    i = _ws(s, i)
    c = s[i]
    if c == "{":
        start, i, keys, val = i, _ws(s, i + 1), {}, {}
        if s[i] == "}":
            return _Node({}, start, i + 1, keys=keys), i + 1
        while True:
            i = _ws(s, i)
            k, i = json.decoder.scanstring(s, i + 1)
            i = _ws(s, i)
            if s[i] != ":":
                raise ValueError("缺冒号")
            node, i = _parse(s, i + 1)
            keys[k], val[k] = node, node.value
            i = _ws(s, i)
            if s[i] == ",":
                i += 1
                continue
            if s[i] == "}":
                return _Node(val, start, i + 1, keys=keys), i + 1
            raise ValueError("对象没闭合")
    if c == "[":
        start, i, items = i, _ws(s, i + 1), []
        if s[i] == "]":
            return _Node([], start, i + 1, items=items), i + 1
        while True:
            node, i = _parse(s, i)
            items.append(node)
            i = _ws(s, i)
            if s[i] == ",":
                i += 1
                continue
            if s[i] == "]":
                return _Node([n.value for n in items], start, i + 1, items=items), i + 1
            raise ValueError("数组没闭合")
    v, end = _DEC.raw_decode(s, i)
    return _Node(v, i, end), end


def _same(a, b):
    return type(a) is type(b) and a == b


def _compact(v):
    return json.dumps(v, ensure_ascii=False, separators=(", ", ": "))


class _Writer:
    def __init__(self, src, unit):
        self.src, self.unit = src, unit

    def text(self, node):
        return self.src[node.start:node.end]

    def oneline(self, node):
        return "\n" not in self.text(node)

    def fresh(self, v, depth, oneline):
        """没有原文可参照的值：单行，或按缩进展开。"""
        if oneline or not isinstance(v, (dict, list)) or not v:
            return _compact(v)
        pad, inner = self.unit * depth, self.unit * (depth + 1)
        if isinstance(v, dict):
            body = ",\n".join(f"{inner}{json.dumps(k, ensure_ascii=False)}: {self.fresh(x, depth + 1, False)}" for k, x in v.items())
            return "{\n" + body + "\n" + pad + "}"
        body = ",\n".join(inner + self.fresh(x, depth + 1, False) for x in v)
        return "[\n" + body + "\n" + pad + "]"

    def value(self, v, node, depth):
        if node is not None and _same(v, node.value):
            return self.text(node)
        if node is None:
            return self.fresh(v, depth, False)
        if isinstance(v, dict) and node.keys is not None:
            if self.oneline(node):
                return _compact(v)
            pad, inner = self.unit * depth, self.unit * (depth + 1)
            sib = [n for n in node.keys.values()]
            parts = []
            for k, x in v.items():
                old = node.keys.get(k)
                if old is not None:
                    parts.append(f"{inner}{json.dumps(k, ensure_ascii=False)}: {self.value(x, old, depth + 1)}")
                else:   # 新键：同级值大多写一行就写一行
                    one = sum(1 for n in sib if isinstance(n.value, (dict, list)) and self.oneline(n)) > \
                        sum(1 for n in sib if isinstance(n.value, (dict, list)) and not self.oneline(n))
                    parts.append(f"{inner}{json.dumps(k, ensure_ascii=False)}: {self.fresh(x, depth + 1, one)}")
            return "{\n" + ",\n".join(parts) + "\n" + pad + "}" if parts else "{}"
        if isinstance(v, list) and node.items is not None:
            if self.oneline(node):
                return _compact(v)
            pad, inner = self.unit * depth, self.unit * (depth + 1)
            olds = node.items
            by_id = {n.value["id"]: n for n in olds if isinstance(n.value, dict) and isinstance(n.value.get("id"), str)}
            used, parts = set(), []
            one = bool(olds) and sum(1 for n in olds if self.oneline(n)) * 2 > len(olds)
            for i, x in enumerate(v):
                cand = None
                eq = next((n for n in olds if id(n) not in used and _same(x, n.value)), None)
                if eq is not None:
                    cand = eq
                elif isinstance(x, dict) and isinstance(x.get("id"), str) and x["id"] in by_id and id(by_id[x["id"]]) not in used:
                    cand = by_id[x["id"]]
                elif i < len(olds) and id(olds[i]) not in used and type(olds[i].value) is type(x) and not by_id:
                    cand = olds[i]
                if cand is not None:
                    used.add(id(cand))
                    parts.append(inner + self.value(x, cand, depth + 1))
                else:
                    parts.append(inner + self.fresh(x, depth + 1, one))
            return "[\n" + ",\n".join(parts) + "\n" + pad + "]" if parts else "[]"
        return self.fresh(v, depth, False)


def _unit(src):
    for line in src.splitlines()[1:]:
        n = len(line) - len(line.lstrip(" "))
        if n:
            return " " * n
    return "  "


def dumps_like(src, obj):
    root, end = _parse(src, 0)
    if src[_ws(src, end):].strip():
        raise ValueError("原文末尾有多余内容")
    out = src[:root.start] + _Writer(src, _unit(src)).value(obj, root, 0) + src[root.end:]
    if json.loads(out) != obj:
        raise ValueError("保留格式写出的内容和目标不一致")
    return out
