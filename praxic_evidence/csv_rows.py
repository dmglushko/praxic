"""Read the keyed-csv/v1 dialect independently of csv.field_size_limit.

The stdlib setting is shared by all threads. In particular, changing it for
one review could change what an unrelated review accepts. Only opening
quotes at the start of a cell introduce quoting, as in csv.reader(strict=True).
"""

import re


def rows(stream, delimiter, columns=None):
    """Yield the header and records from text with untranslated line endings.

    When columns are requested, skip unrelated text but validate its quotes
    and preserve all column positions for width checks.
    """
    tokens = re.compile(
        r'[^"\r\n' + re.escape(delimiter) + r']+|["\r\n' + re.escape(delimiter) + "]"
    )
    record, parts = [], []
    keep = None
    quoted = closed = after_cr = started = False
    for block in iter(lambda: stream.read(64 * 1024), ""):
        for match in tokens.finditer(block):
            token = match[0]
            if after_cr:
                after_cr = False
                if token == "\n":
                    continue
            wanted = keep is None or len(record) in keep
            if quoted:
                if token == '"':
                    quoted, closed = False, True
                elif wanted:
                    parts.append(token)
            elif token == delimiter:
                record.append("".join(parts))
                parts, closed, started = [], False, False
            elif token in ("\r", "\n"):
                if record or started or closed:
                    record.append("".join(parts))
                if columns is not None and keep is None:
                    keep = {i for i, name in enumerate(record) if name in columns}
                yield record
                record, parts, closed, started = [], [], False, False
                after_cr = token == "\r"
            elif closed:
                if token != '"':
                    raise ValueError("Expected delimiter or newline after closing quote")
                if wanted:
                    parts.append('"')
                quoted, closed = True, False
            elif token == '"' and not started:
                quoted = True
            else:
                started = True
                if wanted:
                    parts.append(token)
    if quoted:
        raise ValueError("Unexpected end of quoted field")
    if record or started or closed:
        record.append("".join(parts))
        yield record
