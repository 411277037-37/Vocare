"""Bind health claims to their cited passages without renumbering source IDs."""

import re


_TOKEN = r"(?:\[\s*[+-]?\d+\s*\]|【\s*[+-]?\d+\s*】)"
_CITATIONS = re.compile(rf"{_TOKEN}(?:\s*{_TOKEN})*")
_INDICES = re.compile(r"\[\s*([+-]?\d+)\s*\]|【\s*([+-]?\d+)\s*】")
_FOOTER = re.compile(rf"(?:^|\n)\s*參考來源[：:]\s*((?:{_TOKEN}\s*)+)\s*$")
_SOURCE_MARKER = re.compile(r"(?m)^\[資料 ([1-9]\d*)\]\n")
_SOURCE = re.compile(
    r"(?m)^\[資料 ([1-9]\d*)\]\n標題：[^\n]*\n分類：[^\n]*\n"
    r"資料類型：[^\n]*\n時效範圍：[^\n]*\n"
)


def _indices(text: str) -> tuple[int, ...]:
    return tuple(sorted({int(first or second) for first, second in _INDICES.findall(text)}))


def citation_check_scopes(passages: str, answer: str) -> list[tuple[str, str]]:
    """Return (evidence, verbatim claim) scopes; adjacent identical scopes share a check.

    Opaque/custom evidence retains the callable check's existing contract.
    Production numbered evidence is validated and mechanically restricted.
    """
    headers = list(_SOURCE.finditer(passages))
    markers = list(_SOURCE_MARKER.finditer(passages))
    if passages.startswith("衛教資料：") and (not headers or len(headers) != len(markers)):
        raise ValueError("Numbered evidence contains an incomplete source header")
    if not headers:
        return [(passages, answer)]
    sources = {}
    for index, header in enumerate(headers):
        number = int(header.group(1))
        if number in sources:
            raise ValueError("Evidence contains duplicate source numbers")
        end = headers[index + 1].start() if index + 1 < len(headers) else len(passages)
        sources[number] = passages[header.start():end].strip()
    if any(number not in sources for number in _indices(answer)):
        raise ValueError("Answer cites a source outside the provided evidence")

    footer = _FOOTER.search(answer)
    body = answer[:footer.start()] if footer else answer
    default = _indices(footer.group(1)) if footer else tuple(sources)
    ranges: list[tuple[int, int, tuple[int, ...]]] = []

    def add(start: int, end: int, numbers: tuple[int, ...]) -> None:
        while start < end and body[start] in " \t\r\n。！？!?":
            start += 1
        while end > start and body[end - 1].isspace():
            end -= 1
        if not any(char.isalnum() for char in _INDICES.sub("", body[start:end])):
            return
        if ranges and ranges[-1][2] == numbers:
            ranges[-1] = (ranges[-1][0], end, numbers)
        else:
            ranges.append((start, end, numbers))

    start = 0
    for markers in _CITATIONS.finditer(body):
        end = markers.end()
        while end < len(body) and body[end] in '。！？!?」』”"':
            end += 1
        add(start, end, _indices(markers.group()))
        start = end
    add(start, len(body), default)
    if not ranges:
        raise ValueError("Answer contains no substantive claim")
    return [("衛教資料：\n\n" + "\n\n".join(sources[number] for number in numbers), body[start:end])
            for start, end, numbers in ranges]
