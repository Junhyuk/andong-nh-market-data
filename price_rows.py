"""Read price cells from a verified market detail, in the Android parser's field order."""

import re

FIELDS = ("품목", "품종", "등급", "크기", "중량", "수량", "최고가", "최저가", "평균가")
NUMBER = re.compile(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?")
WEIGHT = re.compile(r"([0-9]+(?:\.[0-9]+)?)(?:\([0-9]+[전후]\))?")
GRADE = re.compile(r"(?:특|상|보)(?:[0-9]+|\s*\([^)]*\))?|보통(?:\s*\([^)]*\))?|[0-9]+등")


def grid(table):
    pending = {}
    for tr in table.elements("tr"):
        values = {idx: text for idx, (count, text) in pending.items()}
        pending = {idx: (count - 1, text) for idx, (count, text) in pending.items() if count > 1}
        col = 0
        for cell in tr.children:
            if isinstance(cell, str) or cell.tag not in {"th", "td"}:
                continue
            while col in values:
                col += 1
            text = cell.text()
            try:
                width = int(cell.attrs.get("colspan", "1"))
                height = int(cell.attrs.get("rowspan", "1"))
            except ValueError:
                return []
            if not (1 <= width <= 64 and 1 <= height <= 5000 and col + width <= 64):
                return []
            for _ in range(width):
                values[col] = text
                if height > 1:
                    pending[col] = (height - 1, text)
                col += 1
        if col:
            yield [values.get(i, "") for i in range(max(values) + 1)]


def select_table(article):
    best = None
    score = (0, 0)
    for content in article.elements(css_class="view-content"):
        for table in content.elements("table"):
            rows = list(grid(table))
            for index, cells in enumerate(rows):
                fields = {}
                for col, value in enumerate(cells):
                    for name in FIELDS:
                        if name in value.replace(" ", ""):
                            fields.setdefault(name, col)
                            break  # 등급(크기) occupies only the grade column.
                if {"중량", "수량", "최고가", "최저가", "평균가"} <= fields.keys() and (
                    "품목" in fields or "품종" in fields
                ):
                    if (len(fields), len(rows)) > score:
                        score = (len(fields), len(rows))
                        best = fields, rows[index + 1:]
                    break
    return best


def valid_row(row):
    if not isinstance(row, list) or len(row) != 9 or any(
        not isinstance(v, str) or len(v) > 80 or re.search(r"[<>@\x00-\x1f]|://", v) for v in row
    ):
        return False
    product, variety, grade, _, weight, quantity, high, low, avg = row
    if not variety or GRADE.fullmatch(variety) or "단위" in (product, grade):
        return False
    weight_match = WEIGHT.fullmatch(weight)
    if not weight_match or float(weight_match[1]) <= 0:
        return False
    if quantity not in ("", "-") and not NUMBER.fullmatch(quantity):
        return False
    if not NUMBER.fullmatch(high) or not NUMBER.fullmatch(avg):
        return False
    mean = float(avg.replace(",", ""))
    if not 0 < mean <= float(high.replace(",", "")):
        return False
    return low in ("", "-") or bool(NUMBER.fullmatch(low) and 0 < float(low.replace(",", "")) <= mean)


def price_rows(article):
    selected = select_table(article)
    if not selected:
        return []
    fields, rows = selected
    result = []
    product = variety = ""
    for cells in rows:
        if not any(v.strip("\ufeff ") for v in cells) or ("최고가" in cells and "최저가" in cells):
            continue
        values = [cells[fields[key]] if key in fields and fields[key] < len(cells) else ""
                  for key in FIELDS]
        product = values[0] or product
        variety = values[1] or variety
        values[:2] = [product, variety or product]
        if valid_row(values):
            result.append(values)
    return result
