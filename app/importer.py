# -*- coding: utf-8 -*-
"""导入解析：xlsx / xls / csv / txt / docx / json -> 统一题目结构。

xlsx/docx 用标准库解析；旧版二进制 xls 使用内置的纯 Python xlrd（BSD 许可）。
"""
import csv
import hashlib
import io
import json
import os
import re
import sys
import zipfile
from xml.etree import ElementTree as ET

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

ALIASES = {
    "stem": ["题干", "题目", "问题", "试题", "题面", "题目内容", "题目正文", "试题内容", "试题正文",
             "考试题目", "题目文本", "question", "stem", "title"],
    "answer": ["答案", "正确答案", "标准答案", "参考答案", "正确选项", "answer", "key"],
    "analysis": ["解析", "答案解析", "试题解析", "题目解析", "解答", "分析", "试题分析",
                 "analysis", "explanation", "comment"],
    "chapter": ["章节", "分类", "类别", "科目", "知识点", "所属章节", "模块", "chapter", "category"],
    "difficulty": ["难度", "难易度", "难度等级", "题目难度", "难度系数", "difficulty", "level"],
    "tag": ["标签", "考点", "关键词", "tag", "tags", "keyword"],
    "qtype": ["题型", "题目类型", "类型", "试题类型", "题目类别", "题型分类",
              "type", "questiontype", "kind"],
}
# 表头常见变体：精确别名没命中时，按关键词兜底识别。
FUZZY_FIELDS = [
    ("qtype", ("题型", "类型")),
    ("analysis", ("解析", "分析")),
    ("answer", ("答案",)),
    ("difficulty", ("难度",)),
    ("chapter", ("章节", "分类", "科目", "知识点")),
    ("tag", ("标签", "考点", "关键词")),
    ("stem", ("题干", "试题内容", "题目内容", "题目", "问题", "试题", "题面")),
]
OPTION_ALIASES = {}
for i, key in enumerate("ABCDEFGH"):
    OPTION_ALIASES.update({
        key: [key, key.lower(), "选项" + key, key + "选项", "选项" + key.lower(), "opt" + key.lower(),
              "option" + key.lower(), "选项" + str(i + 1), str(i + 1)],
    })

TRUE_WORDS = {"对", "正确", "√", "✓", "是", "t", "true", "y", "yes", "a", "1", "对的", "正确的"}
FALSE_WORDS = {"错", "错误", "×", "✗", "否", "f", "false", "n", "no", "b", "0", "错的", "错误的"}

TYPE_WORDS = {
    "single": ["单选", "单项选择", "单选题", "单项选择题", "single", "radio", "1"],
    "multi": ["多选", "多项选择", "多选题", "多项选择题", "不定项", "multi", "checkbox", "2"],
    "judge": ["判断", "判断题", "是非", "是非题", "对错", "judge", "truefalse", "3"],
}

Q_START = re.compile(r"^\s*(?:第\s*)?\d{1,4}\s*[.、．:：)\]）]\s*")
OPT_LINE = re.compile(r"^\s*([A-Ha-h])\s*[.、．:：)\]）]\s*(.*)$")
ANS_LINE = re.compile(r"^\s*(?:参考)?答案\s*[:：]\s*(.*)$")
ANA_LINE = re.compile(r"^\s*(?:答案)?(?:解析|分析|说明)\s*[:：]\s*(.*)$")
CHAP_LINE = re.compile(r"^\s*(?:所属)?(?:章节|分类|知识点)\s*[:：]\s*(.*)$")
SECTION_LINE = re.compile(
    r"^\s*(?:第?[一二三四五六七八九十]+(?:部分|章|节)?[、.．:：]?|[一二三四五六七八九十]+[、.．])\s*"
    r"(单项选择题|多项选择题|不定项选择题|单选题|多选题|判断题|填空题|简答题|论述题|案例分析题|选择题)\s*$")
SECTION_PART = re.compile(r"^\s*第[一二三四五六七八九十]+(?:部分|章|节)\s*[、.．:：]?\s*(.*)$")
INLINE_OPT = re.compile(r"(?:^|[\s　])([A-H])\s*[.、．)]\s*")


def norm_header(text):
    return re.sub(r"[\s\u3000_:：*]", "", str(text or "")).lower()


def build_header_map(row):
    """返回 {列下标: 字段}；无法识别表头则返回 {}。"""
    mapping = {}
    has_stem = False
    for idx, cell in enumerate(row):
        h = norm_header(cell)
        if not h:
            continue
        matched = False
        for field, names in ALIASES.items():
            if h in names:
                mapping[idx] = field
                if field == "stem":
                    has_stem = True
                matched = True
                break
        if matched:
            continue
        for key, names in OPTION_ALIASES.items():
            if h in names:
                mapping[idx] = "opt:" + key
                matched = True
                break
        if matched:
            continue
        for field, words in FUZZY_FIELDS:
            if any(w in h for w in words):
                mapping[idx] = field
                if field == "stem":
                    has_stem = True
                break
    return mapping if has_stem else {}


def clean_text(s):
    s = str(s or "").replace("\r", "").replace("\u00a0", " ").replace("\u3000", " ").strip()
    return re.sub(r"[ \t]{2,}", " ", s)


def strip_number(s):
    return Q_START.sub("", s, count=1).strip()


# ---------------------------------------------------------------- xlsx
def _col_index(ref):
    letters = "".join(ch for ch in ref if ch.isalpha())
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch.upper()) - 64)
    return max(n - 1, 0)


def _cell_text(cell, shared):
    t = cell.get("t")
    if t == "s":
        v = cell.find(NS + "v")
        try:
            return shared[int(v.text)] if v is not None and v.text is not None else ""
        except Exception:
            return ""
    if t == "inlineStr":
        return "".join(x.text or "" for x in cell.iter(NS + "t")).strip()
    v = cell.find(NS + "v")
    raw = v.text if v is not None and v.text is not None else ""
    if t == "b":
        return "TRUE" if raw == "1" else "FALSE"
    if re.fullmatch(r"-?\d+\.0", raw or ""):
        raw = raw[:-2]
    return raw


def read_xlsx(data):
    """返回 [(sheet_name, rows)]"""
    out = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = z.namelist()
        shared = []
        if "xl/sharedStrings.xml" in names:
            try:
                root = ET.fromstring(z.read("xl/sharedStrings.xml"))
                for si in root.findall(NS + "si"):
                    shared.append("".join(t.text or "" for t in si.iter(NS + "t")))
            except ET.ParseError:
                shared = []
        sheets = sorted(
            [n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml", n)],
            key=lambda n: int(re.search(r"sheet(\d+)", n).group(1)),
        )
        for name in sheets:
            try:
                root = ET.fromstring(z.read(name))
            except ET.ParseError:
                continue
            rows = []
            for r in root.iter(NS + "row"):
                cells = {}
                for c in r.findall(NS + "c"):
                    ref = c.get("r") or ""
                    idx = _col_index(ref) if ref else len(cells)
                    cells[idx] = clean_text(_cell_text(c, shared))
                if cells:
                    width = max(cells) + 1
                    rows.append([cells.get(i, "") for i in range(width)])
            if any(any(x for x in row) for row in rows):
                out.append(("Sheet" + name.split("sheet")[-1].split(".")[0], rows))
    return out


def is_legacy_xls(data):
    """Excel 97-2003 的 OLE 复合文档头；有些文件会误用 .xlsx 后缀。"""
    return bool(data) and data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def read_xls(data):
    """返回 [(sheet_name, rows)]，使用内置 xlrd，不依赖系统安装。"""
    try:
        import xlrd
    except ImportError:
        vendor = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
        if vendor not in sys.path:
            sys.path.insert(0, vendor)
        import xlrd
    try:
        book = xlrd.open_workbook(file_contents=data, on_demand=True)
    except Exception as e:
        raise ValueError("旧版 Excel（.xls）解析失败：%s" % e)
    out = []
    try:
        for sheet in book.sheets():
            rows = []
            for i in range(sheet.nrows):
                values = []
                for j in range(sheet.ncols):
                    v = sheet.cell_value(i, j)
                    if isinstance(v, float) and v.is_integer():
                        v = str(int(v))
                    else:
                        v = clean_text(v)
                    values.append(v)
                while values and not values[-1]:
                    values.pop()
                if values and any(values):
                    rows.append(values)
            if rows:
                out.append((sheet.name or ("Sheet%d" % (len(out) + 1)), rows))
    finally:
        try:
            book.release_resources()
        except Exception:
            pass
    return out


# ---------------------------------------------------------------- csv / txt
def decode_text(data):
    for enc in ("utf-8-sig", "utf-8", "gb18030", "big5"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "ignore")


def read_csv(data):
    text = decode_text(data)
    first = text.splitlines()[0] if text.splitlines() else ""
    delim = max([",", "\t", ";"], key=lambda d: first.count(d))
    if first.count(delim) == 0:
        delim = ","
    return ("CSV", [row for row in csv.reader(io.StringIO(text), delimiter=delim)])


# ---------------------------------------------------------------- docx
def read_docx(data):
    """返回 (paragraph_lines, tables)。"""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if "word/document.xml" not in z.namelist():
            raise ValueError("不是有效的 Word(docx) 文件")
        root = ET.fromstring(z.read("word/document.xml"))
    body = root.find(W + "body")
    lines, tables = [], []
    if body is None:
        return lines, tables
    for child in list(body):
        if child.tag == W + "p":
            txt = "".join(t.text or "" for t in child.iter(W + "t"))
            if txt.strip():
                lines.append(clean_text(txt))
        elif child.tag == W + "tbl":
            rows = []
            for tr in child.findall(W + "tr"):
                cells = []
                for tc in tr.findall(W + "tc"):
                    txt = " ".join(
                        "".join(t.text or "" for t in p.iter(W + "t"))
                        for p in tc.findall(W + "p")
                    )
                    cells.append(clean_text(txt))
                if any(cells):
                    rows.append(cells)
            if rows:
                tables.append(rows)
    return lines, tables


# ---------------------------------------------------------------- 文本题解析
def parse_text_block(text):
    """解析“1、题干 / A.选项 / 答案：A / 解析：...”式纯文本。"""
    rows = []
    cur = None
    section = ""

    def start(seed=""):
        nonlocal cur
        cur = {"stem": seed, "options": [], "answer": "", "analysis": "", "chapter": section}

    def flush():
        nonlocal cur
        if cur and (cur["stem"].strip() or cur["options"]):
            rows.append(dict(cur))
        cur = None

    for raw in text.splitlines():
        line = clean_text(raw)
        if not line:
            continue

        sec = SECTION_LINE.match(line)
        if sec:
            flush()
            section = sec.group(1)
            continue
        part = SECTION_PART.match(line)
        if part and not Q_START.match(line):
            flush()
            section = part.group(1).strip() or line
            continue

        chap = CHAP_LINE.match(line)
        if chap and cur:
            cur["chapter"] = chap.group(1).strip()
            continue

        ans = ANS_LINE.match(line)
        if ans and cur:
            cur["answer"] = ans.group(1).strip()
            continue

        ana = ANA_LINE.match(line)
        if ana and cur:
            cur["analysis"] = ana.group(1).strip()
            continue

        opt = OPT_LINE.match(line)
        if opt and cur and (cur["options"] or not cur["answer"]):
            cur["options"].append({"key": opt.group(1).upper(), "text": opt.group(2).strip()})
            continue

        if Q_START.match(line) and (cur is None or cur["answer"] or cur["options"]):
            flush()
            start(strip_number(line))
            _absorb_inline(cur)
            continue

        if cur is None:
            start(line)
            _absorb_inline(cur)
        elif cur["answer"] and not cur["analysis"]:
            cur["analysis"] = (cur["analysis"] + " " + line).strip()
        else:
            cur["stem"] = (cur["stem"] + " " + line).strip()
            _absorb_inline(cur)

    flush()
    return rows


def _absorb_inline(q):
    """把“题干（ ）A.xx B.xx C.xx D.xx”折成 题干 + 选项。"""
    if q["options"]:
        return
    stem = q["stem"]
    pat = re.compile(r"(?<![A-Za-z0-9])([A-H])\s*[.、．)]\s*")
    marks = list(pat.finditer(stem))
    if len(marks) < 2:
        return
    for si, first in enumerate(marks):
        if first.group(1) != "A":
            continue
        seq = [first]
        expect = 66  # B
        for mk in marks[si + 1:]:
            if ord(mk.group(1)) == expect:
                seq.append(mk)
                expect += 1
            elif ord(mk.group(1)) > expect:
                break
        if len(seq) < 2:
            continue
        opts = []
        for i, mk in enumerate(seq):
            end = seq[i + 1].start() if i + 1 < len(seq) else len(stem)
            opts.append({"key": mk.group(1), "text": stem[mk.end():end].strip(" 　,，;；")})
        q["stem"] = stem[:seq[0].start()].strip(" 　（()）")
        q["options"] = opts
        return


# ---------------------------------------------------------------- 归一化
def colorize_type(raw_type):
    if not raw_type:
        return None
    rt = norm_header(raw_type)
    for qtype, words in TYPE_WORDS.items():
        for w in words:
            if rt == norm_header(w) or w in rt:
                return qtype
    return None


def norm_difficulty(raw):
    s = str(raw or "").strip()
    if not s:
        return 3
    if s in ("易", "简单", "容易"):
        return 1
    if s in ("中", "中等", "一般"):
        return 3
    if s in ("难", "困难", "较难"):
        return 5
    m = re.search(r"[1-5]", s)
    if m:
        return int(m.group(0))
    if "★" in s:
        return max(1, min(5, s.count("★")))
    return 3


def norm_answer_letters(raw, option_keys):
    s = str(raw or "").strip().upper().replace("（", "(").replace("）", ")")
    s = s.replace("，", ",").replace("、", ",").replace("；", ",").replace(" ", ",").replace("/", ",")
    letters = re.findall(r"[A-H]", s)
    if not letters:
        # 数字答案 1~8 -> A~H
        digits = re.findall(r"[1-8]", s)
        if digits and len(digits) == len(re.sub(r"[\s,，、；/()]", "", s)):
            letters = [chr(64 + int(d)) for d in digits]
    if not letters:
        return ""
    letters = sorted(set(letters), key=lambda x: option_keys.index(x) if x in option_keys else 99)
    return "".join(letters)


def normalize_row(raw, sheet="", declared_type=None):
    """raw: dict(字段值) -> 标准题目 dict（含 status/message）。"""
    stem = clean_text(raw.get("stem"))
    stem = strip_number(stem) if re.match(r"^\d{1,4}\s*[、.．]", stem or "") else stem

    opts = []
    for key in "ABCDEFGH":
        val = clean_text(raw.get("opt:" + key))
        if val:
            opts.append({"key": key, "text": val})
    # 允许直接传入 options 列表（json 导入）
    if not opts and isinstance(raw.get("options"), list):
        for i, o in enumerate(raw["options"]):
            if isinstance(o, dict):
                k = str(o.get("key") or chr(65 + i)).upper()[:1]
                t = clean_text(o.get("text") or o.get("value") or "")
            else:
                k, t = chr(65 + i), clean_text(o)
            if t:
                opts.append({"key": k, "text": t})

    answer_raw = clean_text(raw.get("answer"))
    declared = colorize_type(declared_type or raw.get("qtype"))
    chapter = clean_text(raw.get("chapter")) or sheet
    row = {
        "qtype": "",
        "stem": stem,
        "options": opts,
        "answer": "",
        "analysis": clean_text(raw.get("analysis")),
        "chapter": chapter,
        "difficulty": norm_difficulty(raw.get("difficulty")),
        "tag": clean_text(raw.get("tag")),
        "status": "ok",
        "message": "",
    }

    if not stem:
        row.update(status="error", message="题干为空")
        return row

    if declared == "judge" or (not opts and str(answer_raw).lower() in TRUE_WORDS | FALSE_WORDS):
        row["qtype"] = "judge"
        row["options"] = [{"key": "A", "text": "正确"}, {"key": "B", "text": "错误"}]
        if str(answer_raw).lower() in TRUE_WORDS:
            row["answer"] = "A"
        elif str(answer_raw).lower() in FALSE_WORDS:
            row["answer"] = "B"
        else:
            letters = norm_answer_letters(answer_raw, ["A", "B"])
            row["answer"] = letters if letters in ("A", "B") else ""
        if not row["answer"]:
            row.update(status="error", message="判断题答案无法识别")
        return row

    # 选择题
    keys = [o["key"] for o in opts]
    # 兼容：A 选项文字误填进题干末尾，导致选项从 B 开始
    if "A" not in keys and opts and "A" in norm_answer_letters(answer_raw, ["A", "B", "C", "D"]):
        for mark in ("（）", "( )", "（ ）", "()"):
            pos = stem.rfind(mark)
            if pos >= 0:
                tail = stem[pos + len(mark):].strip()
                if tail:
                    opts.insert(0, {"key": "A", "text": tail})
                    stem = stem[:pos + len(mark)]
                    row["stem"] = stem
                    keys = [o["key"] for o in opts]
                break
    if len(opts) < 2:
        row.update(status="error", message="选项不足 2 个，且答案不像判断题")
        return row
    letters = norm_answer_letters(answer_raw, keys)
    if not letters:
        if str(answer_raw).lower() in TRUE_WORDS:
            letters = "A"
        elif str(answer_raw).lower() in FALSE_WORDS:
            letters = "B"
    if not letters:
        row.update(status="error", message="答案为空或无法识别")
        return row
    unknown = [x for x in letters if x not in keys]
    if unknown:
        row.update(status="error", message="答案 %s 超出选项范围" % ",".join(unknown))
        return row
    row["answer"] = letters
    if declared in ("single", "multi"):
        row["qtype"] = declared
        if declared == "single" and len(letters) > 1:
            row["message"] = "标注为单选但有多个答案，已按标注处理"
    else:
        row["qtype"] = "multi" if len(letters) > 1 else "single"
    if row["qtype"] == "single" and len(letters) > 1:
        row["qtype"] = "multi"
    return row


def fingerprint(q):
    parts = [q["qtype"], re.sub(r"[\s\u3000]", "", q["stem"])]
    parts += [o["text"] for o in q["options"]]
    parts.append(q["answer"])
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:20]


def rows_from_table(rows, sheet=""):
    out = []
    header_idx = -1
    mapping = {}
    for i, row in enumerate(rows[:30]):
        m = build_header_map(row)
        if m:
            header_idx, mapping = i, m
            break
    if header_idx < 0:
        if rows and max(len(r) for r in rows) <= 2:
            # 单列/双列表格：按纯文本处理
            text = "\n".join(" ".join(c for c in r if c) for r in rows if any(r))
            return parse_text_block(text)
        raise ValueError("未识别到表头，请确认包含“题干/答案”列")

    for row in rows[header_idx + 1:]:
        if not any(clean_text(c) for c in row):
            continue
        raw = {}
        for idx, field in mapping.items():
            if idx < len(row):
                raw[field] = row[idx]
        if not clean_text(raw.get("stem")):
            continue
        raw["sheet"] = sheet
        out.append(raw)
    return out


def parse_file(filename, data):
    ext = os.path.splitext(filename or "")[1].lower().lstrip(".")
    warnings = []
    rows = []

    if is_legacy_xls(data) or ext == "xls":
        for sheet, table in read_xls(data):
            try:
                rows.extend(rows_from_table(table, sheet))
            except ValueError as e:
                warnings.append("%s：%s" % (sheet, e))
    elif ext in ("xlsx", "xlsm"):
        for sheet, table in read_xlsx(data):
            try:
                rows.extend(rows_from_table(table, sheet))
            except ValueError as e:
                warnings.append("%s：%s" % (sheet, e))
    elif ext in ("csv", "tsv"):
        sheet, table = read_csv(data)
        try:
            rows.extend(rows_from_table(table, ""))
        except ValueError as e:
            warnings.append(str(e))
    elif ext in ("txt", "md", "text"):
        rows.extend(parse_text_block(decode_text(data)))
    elif ext == "docx":
        lines, tables = read_docx(data)
        used_table = False
        for table in tables:
            if build_header_map(table[0] if table else []):
                rows.extend(rows_from_table(table, ""))
                used_table = True
        if not used_table:
            rows.extend(parse_text_block("\n".join(lines)))
    elif ext == "json":
        try:
            obj = json.loads(decode_text(data))
        except json.JSONDecodeError as e:
            raise ValueError("JSON 解析失败：%s" % e)
        if isinstance(obj, dict):
            obj = obj.get("questions") or obj.get("data") or []
        for item in obj:
            if isinstance(item, dict):
                rows.append({
                    "stem": item.get("stem") or item.get("题干") or item.get("question"),
                    "answer": item.get("answer") or item.get("答案"),
                    "analysis": item.get("analysis") or item.get("解析") or "",
                    "chapter": item.get("chapter") or item.get("章节") or "",
                    "difficulty": item.get("difficulty") or item.get("难度"),
                    "tag": item.get("tag") or item.get("标签") or "",
                    "qtype": item.get("qtype") or item.get("题型"),
                    "options": item.get("options") or [],
                })
    else:
        raise ValueError("暂不支持 .%s 格式，请另存为 xlsx / csv / txt / docx 后再导入" % ext)

    if not rows:
        detail = "；".join(str(w)[:120] for w in warnings[:3])
        raise ValueError("没有解析到题目，请检查表头是否包含“题干/试题内容”和“答案”列，或换用模板。%s" % (("原因：" + detail) if detail else ""))

    result = []
    for i, raw in enumerate(rows):
        row = normalize_row(raw, raw.get("sheet", ""))
        if row["status"] == "ok":
            row["fingerprint"] = fingerprint(row)
        result.append(row)

    ok = sum(1 for r in result if r["status"] == "ok")
    return {
        "rows": result,
        "warnings": warnings,
        "total": len(result),
        "ok": ok,
        "error": sum(1 for r in result if r["status"] == "error"),
        "dup": 0,
        "filename": filename,
    }
