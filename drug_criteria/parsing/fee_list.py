"""Read only classified name cells. Subrows do not inherit the previous code."""


def name_cells(tables):
    for table in tables:
        rows = {}
        for cell in table["cells"]:
            rows.setdefault(cell["row"], {})[cell["col"]] = cell["text"]
        columns = None
        for number, row in sorted(rows.items()):
            header = {''.join(text.split()): col for col, text in row.items()}
            if {"분류번호", "코드", "분류"} <= header.keys():
                columns = header["분류번호"], header["코드"], header["분류"]
                continue
            if columns is None:
                continue
            classification, code, name = (row.get(col, "").strip() for col in columns)
            if classification and name:
                yield dict(classification=classification, code=code, cell=name,
                           table=table["index"], row=number, column=columns[2])
