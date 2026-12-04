# -*- coding: utf-8 -*-
"""文档编号引用门禁：正文/表格不得用模板编号，052 追溯矩阵编号必须指向正确文档。

用法：
    python check_refs.py <目录或文件> [更多文件...]

判据（注册人 2026-11-19）：
1. 正文段与表格中不得出现 `QR/RD/0xx` 模板编号（页眉页脚沿用模板版号，不在扫描范围）；
2. 052 追溯矩阵「软件验证报告/文件编号」必须指向 069，「软件确认报告」必须指向 032，
   两者互串即失败；
3. 052 追溯矩阵中的文件编号必须为项目编号格式（如 052-03GSR2609010-001），不得留模板编号；
4. 「参考资料」清单不得列《风险管理文档》（注册人 2026-11-23：风险管理资料另行提交，不进软件文档参考资料；
   清单只列本项目软件文档族与产品说明书／技术要求）。
5. RD-029 需求阶段不填写具体软件发布版号，含正文、表格和文本框。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from docx import Document

QR_RD = re.compile(r"QR/RD/\d{3}")
PROJECT_ID = re.compile(r"^\d{3}-[A-Za-z0-9]{8,}-\d{3}$")
MAP = (("验证报告", "069"), ("确认报告", "032"))
REF_ITEM = re.compile(r"^(?:\d+[)）.、]|[（(]\d+[)）])\s*(?:《[^》]+》[；;。、,，]?\s*)+$")
RISK_DOC = re.compile(r"《?风险(?:管理|管控)文档》?")
REF_HEAD = re.compile(r"^(?:\d+(?:\.\d+)*\s*)?参考资料$")


VERSION_DIGITS = r"\d+(?:\s*[.．]\s*\d+)*"
VERSION_TOKEN = rf"(?:[EM]\s*)?[Vv]\s*{VERSION_DIGITS}"
SOFTWARE_VERSION_LABEL = (
    r"(?:(?:(?:嵌入式|设备端|移动端)?软件|固件)\s*)?"
    r"(?:发布版(?:本号?|号)|完整版本号?|软件版(?:本号?|号))"
)
SOFTWARE_VERSION_FIELD = re.compile(rf"{SOFTWARE_VERSION_LABEL}[\s：:=]*$")
EXPLICIT_SOFTWARE_VERSION = re.compile(
    rf"(?:{SOFTWARE_VERSION_LABEL}|(?:软件系统|软件|固件)\s*(?=[EMVv]))"
    rf"\s*(?:为|是)?[\s：:=（(]*"
    rf"(?:{VERSION_TOKEN}|{VERSION_DIGITS})(?![0-9.．])"
)
EXTERNAL_VERSION_LABEL = r"(?:(?:使用|产品)?说明书|模板|文档|文件|协议|标准)\s*(?:的\s*)?(?:发布)?版(?:本号?|次|号)"
EXTERNAL_VERSION_FIELD = re.compile(rf"{EXTERNAL_VERSION_LABEL}[\s：:=]*$")
EXTERNAL_VERSION_TEXT = re.compile(
    rf"{EXTERNAL_VERSION_LABEL}\s*(?:为|是)?[\s：:=（(]*(?:{VERSION_TOKEN}|{VERSION_DIGITS})"
)
VERSION_ONLY = re.compile(rf"[（(]?\s*{VERSION_TOKEN}\s*[）)]?[。；;]?")
FIELD_VALUE = re.compile(rf"[（(]?\s*(?:{VERSION_TOKEN}|{VERSION_DIGITS})\s*[）)]?[。；;]?")


def paragraph_text(element):
    return "".join(element.xpath("./w:r/w:t/text() | ./w:hyperlink/w:r/w:t/text()")).strip()


def is_external_version_field_value(para):
    previous = para.getprevious()
    if previous is not None and previous.tag.endswith("}p"):
        if EXTERNAL_VERSION_FIELD.fullmatch(paragraph_text(previous)):
            return True
    cell = para.getparent()
    if cell.tag.endswith("}tc"):
        label_cell = cell.getprevious()
        if label_cell is not None and label_cell.tag.endswith("}tc"):
            label = " ".join(paragraph_text(p) for p in label_cell.xpath("./w:p")).strip()
            return bool(EXTERNAL_VERSION_FIELD.fullmatch(label))
    return False


def check_rd029_release_version(path, doc):
    """需求阶段不得登记产品软件的具体发布版号。"""
    errors = []
    body = doc.element.body
    for index, para in enumerate(body.xpath(".//w:p"), 1):
        value = paragraph_text(para)
        explicit = EXPLICIT_SOFTWARE_VERSION.search(EXTERNAL_VERSION_TEXT.sub("", value))
        standalone = VERSION_ONLY.fullmatch(value) and not is_external_version_field_value(para)
        if explicit or standalone:
            errors.append(f"{path.name} RD-029 不得写具体软件发布版号（段落 {index}）：{value[:160]}")
        elif SOFTWARE_VERSION_FIELD.fullmatch(value):
            follow = para.getnext()
            if follow is not None and follow.tag.endswith("}p"):
                supplied = paragraph_text(follow)
                if FIELD_VALUE.fullmatch(supplied):
                    errors.append(f"{path.name} RD-029 发布版号字段必须留空（段落 {index}）：{supplied}")

    for index, row in enumerate(body.xpath(".//w:tr"), 1):
        values = [
            " ".join(paragraph_text(p) for p in cell.xpath("./w:p")).strip()
            for cell in row.xpath("./w:tc")
        ]
        for label, supplied in zip(values, values[1:]):
            if SOFTWARE_VERSION_FIELD.fullmatch(label) and FIELD_VALUE.fullmatch(supplied):
                errors.append(f"{path.name} RD-029 发布版号字段必须留空（表格行 {index}）：{label} {supplied}")
    return errors


def doc_texts(doc):
    for para in doc.paragraphs:
        yield "段落", para.text.strip()
    for ti, table in enumerate(doc.tables):
        for ri, row in enumerate(table.rows):
            for ci, cell in enumerate(row.cells):
                yield "表%d r%dc%d" % (ti, ri, ci), cell.text.strip()


def check_qr_rd(path, doc):
    errors = []
    for where, text in doc_texts(doc):
        if QR_RD.search(text):
            errors.append("%s %s 使用模板编号：%s" % (path.name, where, text[:40]))
    return errors


def check_trace_matrix(path, doc):
    """按「标签行 + 值行」核对 052 追溯矩阵。"""
    errors = []
    for ti, table in enumerate(doc.tables):
        rows = table.rows
        for ri, row in enumerate(rows):
            labels = [c.text.strip() for c in row.cells]
            # 追溯矩阵形态：整行每一列都是「…文件编号」标签；封面表只有首列是标签
            if not labels or not all("文件编号" in x for x in labels):
                continue
            values = [c.text.strip() for c in rows[ri + 1].cells] if ri + 1 < len(rows) else []
            for ci, label in enumerate(labels):
                if "文件编号" not in label or ci >= len(values):
                    continue
                value = values[ci]
                if not value:
                    continue
                for key, expect in MAP:
                    if key in label and expect not in value:
                        errors.append("%s 表%d「%s」填了 %s，应为 RD-%s 对应编号"
                                      % (path.name, ti, label, value, expect))
                if not PROJECT_ID.match(value) and not any(k in label for k in ("验证报告", "确认报告")):
                    errors.append("%s 表%d「%s」编号非项目编号格式：%s"
                                  % (path.name, ti, label, value))
    return errors


def check_reference_list(path, doc):
    """「参考资料」清单不得列《风险管理文档》；兼容编号条目与章节内任意行两种形态。"""
    errors, in_ref = [], False
    for para in doc.paragraphs:
        t = para.text.strip()
        if not t:
            continue
        if REF_HEAD.match(t):
            in_ref = True
            continue
        if in_ref and (re.match(r"^第[一二三四五六七八九十]+[章部分]", t)
                       or re.match(r"^\d+(?:\.\d+)+\s*\S", t)
                       or re.match(r"^[一二三四五六七八九十]+、", t)):
            in_ref = False
        if RISK_DOC.search(t) and (in_ref or REF_ITEM.match(t)):
            msg = "%s 「参考资料」不得列《风险管理文档》：%s" % (path.name, t[:40])
            if msg not in errors:
                errors.append(msg)
    return errors


def check_doc(path: Path):
    doc = Document(str(path))
    errors = check_qr_rd(path, doc)
    errors += check_reference_list(path, doc)
    if path.name.startswith("RD-029"):
        errors += check_rd029_release_version(path, doc)
    if path.name.startswith("RD-052"):
        errors += check_trace_matrix(path, doc)
    return errors


def main(argv):
    docs = []
    for raw in argv:
        p = Path(raw)
        if p.is_dir():
            docs += [x for x in sorted(p.iterdir())
                     if x.suffix.lower() == ".docx" and x.name.startswith("RD-")]
        else:
            docs.append(p)
    if not docs:
        print("未找到待检文档")
        return 1

    errors = []
    for path in docs:
        try:
            errors += check_doc(path)
        except Exception as exc:  # 损坏/加密文件也按失败处理
            errors.append("%s 读取失败：%s" % (path.name, exc))

    if errors:
        print("文档编号引用检查失败：")
        for e in errors:
            print("  -", e)
        return 1
    print("文档编号引用检查通过：%d 份" % len(docs))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
